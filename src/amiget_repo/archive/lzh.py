# SPDX-License-Identifier: GPL-3.0-or-later
"""LZH static-Huffman codec used by LHA methods -lh5-, -lh6- and -lh7-.

Decoder: full implementation of the block format (bit lengths for the
"temporary" tree, the literal/length tree and the position tree).
Encoder: an honest LZSS + Huffman encoder for -lh5- (hash-chain matcher,
length-limited canonical Huffman codes). It favours clarity over ratio.
"""

from __future__ import annotations

import heapq

__all__ = ["LzhError", "decode", "encode_lh5", "method_dicbit"]

NC = 510  # 256 literals + 256 - 3 + 2 lengths
NT = 19
TBIT = 5
CBIT = 9
THRESHOLD = 3
MAXMATCH = 256
MAX_CODE_LEN = 16

_METHODS = {"-lh5-": 13, "-lh6-": 15, "-lh7-": 16}


class LzhError(ValueError):
    pass


def method_dicbit(method: str) -> int:
    try:
        return _METHODS[method]
    except KeyError:
        raise LzhError(f"unsupported method {method}") from None


class _BitReader:
    __slots__ = ("data", "pos", "buf", "nbits")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.buf = 0
        self.nbits = 0

    def _fill(self, n: int) -> None:
        while self.nbits < n:
            if self.pos < len(self.data):
                self.buf = (self.buf << 8) | self.data[self.pos]
            else:
                # Past the end: feed zero bits but remember overrun for sanity checks.
                self.buf <<= 8
                if self.pos > len(self.data) + 8:
                    raise LzhError("compressed data truncated")
            self.pos += 1
            self.nbits += 8

    def peek(self, n: int) -> int:
        self._fill(n)
        return (self.buf >> (self.nbits - n)) & ((1 << n) - 1)

    def skip(self, n: int) -> None:
        self._fill(n)
        self.nbits -= n
        self.buf &= (1 << self.nbits) - 1

    def get(self, n: int) -> int:
        if n == 0:
            return 0
        v = self.peek(n)
        self.skip(n)
        return v


class _Table:
    """Canonical Huffman decode table (LHA's make_table assigns codes canonically)."""

    __slots__ = ("single", "maxlen", "table")

    def __init__(self, lengths: list[int] | None = None, single: int | None = None) -> None:
        self.single = single
        self.maxlen = 0
        self.table: list[int] = []
        if lengths is not None:
            self._build(lengths)

    def _build(self, lengths: list[int]) -> None:
        maxlen = max(lengths) if lengths else 0
        if maxlen == 0:
            raise LzhError("empty Huffman tree")
        if maxlen > MAX_CODE_LEN:
            raise LzhError("Huffman code too long")
        # Kraft check: reject oversubscribed codes. Incomplete codes are tolerated
        # (some encoders emit them); unused bit patterns decode to an error.
        total = sum(1 << (maxlen - n) for n in lengths if n)
        if total > (1 << maxlen):
            raise LzhError("invalid (oversubscribed) Huffman tree")
        self.maxlen = maxlen
        table = [-1] * (1 << maxlen)
        code = 0
        for length in range(1, maxlen + 1):
            for sym, n in enumerate(lengths):
                if n != length:
                    continue
                span = 1 << (maxlen - length)
                start = code << (maxlen - length)
                entry = (sym << 5) | length
                for k in range(start, start + span):
                    table[k] = entry
                code += 1
            code <<= 1
        self.table = table

    def decode(self, br: _BitReader) -> int:
        if self.single is not None:
            return self.single
        e = self.table[br.peek(self.maxlen)]
        if e < 0:
            raise LzhError("invalid Huffman code in stream")
        br.skip(e & 31)
        return e >> 5


def _read_pt_len(br: _BitReader, nn: int, nbit: int, i_special: int) -> _Table:
    n = br.get(nbit)
    if n == 0:
        c = br.get(nbit)
        if c >= nn:
            raise LzhError("invalid single-symbol tree")
        return _Table(single=c)
    if n > nn:
        raise LzhError("too many code lengths")
    lengths = [0] * nn
    i = 0
    while i < n:
        c = br.peek(3)
        br.skip(3)
        if c == 7:
            while br.get(1):
                c += 1
                if c > MAX_CODE_LEN:
                    raise LzhError("code length too long")
        lengths[i] = c
        i += 1
        if i == i_special:
            z = br.get(2)
            while z > 0 and i < nn:
                lengths[i] = 0
                i += 1
                z -= 1
    return _Table(lengths)


def _read_c_len(br: _BitReader, pt: _Table) -> _Table:
    n = br.get(CBIT)
    if n == 0:
        c = br.get(CBIT)
        if c >= NC:
            raise LzhError("invalid single-symbol literal tree")
        return _Table(single=c)
    if n > NC:
        raise LzhError("too many literal code lengths")
    lengths = [0] * NC
    i = 0
    while i < n:
        c = pt.decode(br)
        if c <= 2:
            if c == 0:
                count = 1
            elif c == 1:
                count = br.get(4) + 3
            else:
                count = br.get(CBIT) + 20
            if i + count > NC:
                raise LzhError("zero run overflows the literal tree")
            i += count
        else:
            lengths[i] = c - 2
            i += 1
    return _Table(lengths)


def decode(data: bytes, original_size: int, method: str) -> bytes:
    dicbit = method_dicbit(method)
    np_ = dicbit + 1
    pbit = 4 if np_ < 16 else 5
    dicsize = 1 << dicbit
    br = _BitReader(data)
    out = bytearray()
    blocksize = 0
    ctab = ptab = None
    while len(out) < original_size:
        if blocksize == 0:
            blocksize = br.get(16)
            if blocksize == 0:
                raise LzhError("zero-length block")
            ttab = _read_pt_len(br, NT, TBIT, 3)
            ctab = _read_c_len(br, ttab)
            ptab = _read_pt_len(br, np_, pbit, -1)
        assert ctab is not None and ptab is not None
        blocksize -= 1
        c = ctab.decode(br)
        if c < 256:
            out.append(c)
            continue
        length = c - 256 + THRESHOLD
        j = ptab.decode(br)
        if j:
            j = (1 << (j - 1)) + br.get(j - 1)
        dist = j + 1
        if dist > len(out) or dist > dicsize:
            raise LzhError("match distance beyond start of data")
        start = len(out) - dist
        if dist >= length:
            out += out[start : start + length]
        else:
            for k in range(length):
                out.append(out[start + k])
        if br.pos > len(data) + 8:
            raise LzhError("compressed data truncated")
    if len(out) > original_size:
        raise LzhError("decoded data longer than the original size")
    return bytes(out)


# ----------------------------------------------------------------------------------------
# Encoder (-lh5-)
# ----------------------------------------------------------------------------------------


class _BitWriter:
    def __init__(self) -> None:
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, nbits: int, value: int) -> None:
        if nbits == 0:
            return
        assert 0 <= value < (1 << nbits), (nbits, value)
        self.acc = (self.acc << nbits) | value
        self.n += nbits
        while self.n >= 8:
            self.n -= 8
            self.out.append((self.acc >> self.n) & 0xFF)
        self.acc &= (1 << self.n) - 1

    def flush(self) -> bytes:
        if self.n:
            self.out.append((self.acc << (8 - self.n)) & 0xFF)
            self.acc = 0
            self.n = 0
        return bytes(self.out)


def _huffman_lengths(freq: list[int], limit: int = MAX_CODE_LEN) -> list[int]:
    """Code lengths for the given frequencies, limited to ``limit`` bits."""
    syms = [i for i, f in enumerate(freq) if f > 0]
    lengths = [0] * len(freq)
    if not syms:
        return lengths
    if len(syms) == 1:
        lengths[syms[0]] = 1
        return lengths
    work = list(freq)
    while True:
        heap: list[tuple[int, int, list[int]]] = []
        for order, s in enumerate(syms):
            heap.append((work[s], order, [s]))
        heapq.heapify(heap)
        depth = dict.fromkeys(syms, 0)
        counter = len(syms)
        while len(heap) > 1:
            f1, _, a = heapq.heappop(heap)
            f2, _, b = heapq.heappop(heap)
            for s in a:
                depth[s] += 1
            for s in b:
                depth[s] += 1
            heapq.heappush(heap, (f1 + f2, counter, a + b))
            counter += 1
        if max(depth.values()) <= limit:
            for s, d in depth.items():
                lengths[s] = d
            return lengths
        # Flatten the distribution and retry; terminates because frequencies converge to 1.
        work = [(f + 1) // 2 if f else 0 for f in work]


def _canonical_codes(lengths: list[int]) -> list[int]:
    codes = [0] * len(lengths)
    code = 0
    maxlen = max(lengths) if lengths else 0
    for length in range(1, maxlen + 1):
        for sym, n in enumerate(lengths):
            if n == length:
                codes[sym] = code
                code += 1
        code <<= 1
    return codes


def _lz_tokens(data: bytes, dicsize: int) -> list[tuple[int, int]]:
    """Greedy LZSS with hash chains. Tokens: (literal, -1) or (length, distance)."""
    tokens: list[tuple[int, int]] = []
    n = len(data)
    head: dict[bytes, int] = {}
    prev = [-1] * n
    i = 0
    max_chain = 64

    def insert(pos: int) -> None:
        if pos + 3 <= n:
            key = data[pos : pos + 3]
            prev[pos] = head.get(key, -1)
            head[key] = pos

    while i < n:
        best_len = 0
        best_dist = 0
        if i + THRESHOLD <= n:
            cand = head.get(data[i : i + 3], -1)
            chain = 0
            limit = min(MAXMATCH, n - i)
            while cand >= 0 and i - cand <= dicsize and chain < max_chain:
                length = 0
                while length < limit and data[cand + length] == data[i + length]:
                    length += 1
                if length > best_len:
                    best_len = length
                    best_dist = i - cand
                    if length == limit:
                        break
                cand = prev[cand]
                chain += 1
        if best_len >= THRESHOLD:
            tokens.append((best_len, best_dist))
            for k in range(best_len):
                insert(i + k)
            i += best_len
        else:
            tokens.append((data[i], -1))
            insert(i)
            i += 1
    return tokens


def _pos_code(dist: int) -> tuple[int, int, int]:
    """(symbol, extra bit count, extra value) for a match distance."""
    o = dist - 1
    if o == 0:
        return 0, 0, 0
    sym = o.bit_length()
    return sym, sym - 1, o - (1 << (sym - 1))


def _write_pt_len(bw: _BitWriter, lengths: list[int], nbit: int, i_special: int) -> None:
    n = len(lengths)
    while n > 0 and lengths[n - 1] == 0:
        n -= 1
    bw.put(nbit, n)
    i = 0
    while i < n:
        k = lengths[i]
        i += 1
        if k <= 6:
            bw.put(3, k)
        else:
            bw.put(k - 3, (1 << (k - 3)) - 2)
        if i == i_special:
            j = i
            while j < min(6, n) and lengths[j] == 0:
                j += 1
            bw.put(2, j - i)
            i = j


def _encode_block(bw: _BitWriter, tokens: list[tuple[int, int]], np_: int, pbit: int) -> None:
    c_freq = [0] * NC
    p_freq = [0] * np_
    for a, d in tokens:
        if d < 0:
            c_freq[a] += 1
        else:
            c_freq[a - THRESHOLD + 256] += 1
            p_freq[_pos_code(d)[0]] += 1
    bw.put(16, len(tokens))

    c_used = [i for i, f in enumerate(c_freq) if f]
    c_single = len(c_used) == 1
    if c_single:
        # t-tree: n=0 single symbol 0; c-tree: n=0 single symbol.
        bw.put(TBIT, 0)
        bw.put(TBIT, 0)
        bw.put(CBIT, 0)
        bw.put(CBIT, c_used[0])
        c_len = [0] * NC
        c_code = [0] * NC
    else:
        c_len = _huffman_lengths(c_freq)
        c_code = _canonical_codes(c_len)
        n = NC
        while n > 0 and c_len[n - 1] == 0:
            n -= 1
        # Frequencies for the temporary tree.
        t_freq = [0] * NT
        runs: list[tuple[str, int]] = []
        i = 0
        while i < n:
            k = c_len[i]
            i += 1
            if k == 0:
                count = 1
                while i < n and c_len[i] == 0:
                    i += 1
                    count += 1
                runs.append(("z", count))
                if count <= 2:
                    t_freq[0] += count
                elif count <= 18:
                    t_freq[1] += 1
                elif count == 19:
                    t_freq[0] += 1
                    t_freq[1] += 1
                else:
                    t_freq[2] += 1
            else:
                runs.append(("l", k))
                t_freq[k + 2] += 1
        t_used = [s for s, f in enumerate(t_freq) if f]
        if len(t_used) == 1:
            bw.put(TBIT, 0)
            bw.put(TBIT, t_used[0])
            t_len = [0] * NT
            t_code = [0] * NT
        else:
            t_len = _huffman_lengths(t_freq)
            t_code = _canonical_codes(t_len)
            _write_pt_len(bw, t_len, TBIT, 3)

        def tput(sym: int) -> None:
            bw.put(t_len[sym], t_code[sym])

        bw.put(CBIT, n)
        for kind, v in runs:
            if kind == "l":
                tput(v + 2)
            elif v <= 2:
                for _ in range(v):
                    tput(0)
            elif v <= 18:
                tput(1)
                bw.put(4, v - 3)
            elif v == 19:
                tput(0)
                tput(1)
                bw.put(4, 15)
            else:
                tput(2)
                bw.put(CBIT, v - 20)

    p_used = [i for i, f in enumerate(p_freq) if f]
    p_single = len(p_used) <= 1
    if p_single:
        bw.put(pbit, 0)
        bw.put(pbit, p_used[0] if p_used else 0)
        p_len = [0] * np_
        p_code = [0] * np_
    else:
        p_len = _huffman_lengths(p_freq)
        p_code = _canonical_codes(p_len)
        _write_pt_len(bw, p_len, pbit, -1)

    for a, d in tokens:
        if d < 0:
            if not c_single:
                bw.put(c_len[a], c_code[a])
        else:
            c = a - THRESHOLD + 256
            if not c_single:
                bw.put(c_len[c], c_code[c])
            sym, nextra, extra = _pos_code(d)
            if not p_single:
                bw.put(p_len[sym], p_code[sym])
            bw.put(nextra, extra)


def encode_lh5(data: bytes, block_tokens: int = 0x4000) -> bytes:
    """Compress ``data`` with -lh5- (8 KiB window)."""
    dicbit = 13
    np_ = dicbit + 1
    pbit = 4
    tokens = _lz_tokens(data, (1 << dicbit) - 1)
    bw = _BitWriter()
    for start in range(0, len(tokens), block_tokens):
        _encode_block(bw, tokens[start : start + block_tokens], np_, pbit)
    return bw.flush()

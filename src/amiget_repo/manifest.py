# SPDX-License-Identifier: GPL-3.0-or-later
"""Package manifests: JSON Schema + semantic validation (SPEC-001, SPEC-006 §3/§4)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema

from .canonjson import JsonError, load_strict, loads_strict
from .conditions import ConditionError, canonical_condition, validate_condition
from .deps import DepError, parse_constraint, parse_dependency, parse_provide, split_id
from .paths import PathError, check_pattern, check_source_path, parse_destination
from .version import Version, VersionError, parse_version

__all__ = [
    "DEP_FIELDS",
    "KNOWN_OPS",
    "RESERVED_OPS",
    "Issue",
    "Manifest",
    "ValidationResult",
    "load_genres",
    "load_schema",
    "schema_dir",
    "validate_manifest",
    "validate_manifest_file",
]

KNOWN_OPS = (
    "copy",
    "copy_tree",
    "copy_glob",
    "mkdir",
    "set_protection",
    "set_comment",
    "install_config",
    "remove_owned",
)
RESERVED_OPS = (
    "create_assign",
    "add_path",
    "startup_entry",
    "set_tooltype",
    "patch",
    "whdload_install",
    "run",
    "script",
)
SOURCE_OPS = ("copy", "copy_tree", "copy_glob", "install_config")
DEP_FIELDS = ("depends", "recommends", "suggests", "conflicts", "replaces")
QUALITY_ORDER = ("discovered", "draft", "validated", "tested", "published")

# ISO 639-1 two-letter codes.
ISO639_1 = frozenset(
    """aa ab ae af ak am an ar as av ay az ba be bg bi bm bn bo br bs ca ce ch co cr cs cu cv cy
    da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu
    hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb
    lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om
    or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw
    ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu""".split()
)


def schema_dir() -> Path:
    here = Path(__file__).resolve().parent
    packaged = here / "schemas"
    if (packaged / "package-manifest-1.schema.json").is_file():
        return packaged
    return here.parents[1] / "schemas"


@cache
def load_schema() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (schema_dir() / "package-manifest-1.schema.json").read_text(encoding="utf-8")
    )
    return data


@cache
def _validator() -> Any:
    return jsonschema.Draft202012Validator(load_schema())


@cache
def load_genres() -> frozenset[str]:
    words = set()
    for line in (schema_dir() / "game-genres.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            words.add(line)
    return frozenset(words)


@dataclass(frozen=True)
class Issue:
    level: str  # "error" | "warning"
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.level}: {self.path or '/'}: {self.message}"


@dataclass
class ValidationResult:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, path: str, msg: str) -> None:
        self.errors.append(Issue("error", path, msg))

    def warn(self, path: str, msg: str) -> None:
        self.warnings.append(Issue("warning", path, msg))

    def all(self) -> list[Issue]:
        return [*self.errors, *self.warnings]


@dataclass
class Manifest:
    """A validated manifest plus derived values."""

    data: dict[str, Any]
    origin: str = ""

    @property
    def id(self) -> str:
        return str(self.data["id"])

    @property
    def kind(self) -> str:
        return str(self.data.get("kind", "software"))

    @property
    def epoch(self) -> int:
        return int(self.data.get("epoch", 0))

    @property
    def upstream(self) -> str:
        return str(self.data["version"])

    @property
    def revision(self) -> int:
        return int(self.data["revision"])

    @property
    def version(self) -> Version:
        return Version(self.epoch, self.upstream, self.revision)

    @property
    def quality(self) -> str | None:
        q = self.data.get("quality")
        return str(q) if q is not None else None

    def identity(self) -> tuple[str, int, str, int]:
        return (self.id, self.epoch, self.upstream, self.revision)

    def snapshot_relpath(self) -> str:
        ns, name = split_id(self.id)
        return f"packages/{ns or 'pkg'}/{name}/{self.epoch}-{self.upstream}-{self.revision}.json"


def _ptr(*parts: object) -> str:
    return "/" + "/".join(str(p) for p in parts)


def _schema_errors(obj: Any, res: ValidationResult) -> None:
    errs = sorted(_validator().iter_errors(obj), key=lambda e: (list(map(str, e.path)), e.message))
    for e in errs:
        path = _ptr(*e.path) if e.path else ""
        msg = e.message
        if e.validator == "oneOf" and isinstance(e.instance, dict) and "op" in e.instance:
            # Make step errors readable: re-validate against the matching branch.
            best = _best_step_error(e)
            if best:
                msg = best
        if len(msg) > 300:
            msg = msg[:300] + "…"
        res.error(path, f"schema: {msg}")


def _best_step_error(err: Any) -> str | None:
    op = err.instance.get("op")
    for sub in err.context or []:
        schema_op = (
            sub.schema.get("properties", {}).get("op", {}) if isinstance(sub.schema, dict) else {}
        )
        if isinstance(schema_op, dict) and schema_op.get("const") == op:
            return f"step {op!r}: {sub.message}"
    return None


def _check_dest(
    res: ValidationResult, path: str, value: Any, options: dict[str, Any], trailing: bool = False
) -> Any:
    if not isinstance(value, str):
        return None
    try:
        d = parse_destination(value, allow_trailing_slash=trailing)
    except PathError as e:
        res.error(path, str(e))
        return None
    for var in d.variables:
        if var.startswith("OPT:"):
            name = var[4:]
            opt = options.get(name)
            if not isinstance(opt, dict):
                res.error(path, f"${{{var}}} references unknown option {name!r}")
            elif opt.get("type") == "bool":
                res.error(path, f"${{{var}}}: bool options cannot be substituted into paths")
            elif opt.get("type") == "enum":
                for v in opt.get("values") or []:
                    if (
                        not isinstance(v, str)
                        or "/" in v
                        or ":" in v
                        or "\x00" in v
                        or v in (".", "..")
                    ):
                        res.error(path, f"${{{var}}}: enum value {v!r} is not a valid path segment")
    return d


def validate_manifest(obj: Any, *, strict_schema: bool = True) -> ValidationResult:
    """Validate a parsed manifest object. Returns errors and lint warnings."""
    res = ValidationResult()
    if not isinstance(obj, dict):
        res.error("", "manifest must be a JSON object")
        return res
    _schema_errors(obj, res)
    if res.errors and strict_schema:
        # Semantic checks assume structurally valid input; still run the safe subset.
        _semantic(obj, res, structural_ok=False)
        return res
    _semantic(obj, res, structural_ok=True)
    return res


def _semantic(m: dict[str, Any], res: ValidationResult, structural_ok: bool) -> None:
    kind = m.get("kind", "software")
    pkg_id = m.get("id")
    options: dict[str, Any] = (
        {k: v for k, v in (m.get("options") or {}).items() if not k.startswith("x-")}
        if isinstance(m.get("options"), dict)
        else {}
    )
    variant_list = m.get("variants") if isinstance(m.get("variants"), list) else None
    variant_ids: list[str] = (
        [str(v["id"]) for v in variant_list if isinstance(v, dict) and isinstance(v.get("id"), str)]
        if variant_list
        else ["default"]
    )

    # identity
    if isinstance(pkg_id, str) and pkg_id.startswith("api:"):
        res.error("/id", "api: IDs are capability-only and can never be package IDs")
    for key, limit in (("name", 128), ("summary", 160)):
        v = m.get(key)
        if isinstance(v, str) and len(v.encode("utf-8")) > limit:
            res.error(f"/{key}", f"longer than {limit} bytes")
    if isinstance(m.get("version"), str):
        try:
            parse_version(m["version"])
        except VersionError as e:
            res.error("/version", str(e))
        if "_" in m["version"] or ":" in m["version"]:
            res.error("/version", "'_' and ':' are not allowed in upstream versions")

    # dependencies
    for f in DEP_FIELDS:
        vals = m.get(f)
        if not isinstance(vals, list):
            continue
        for i, s in enumerate(vals):
            if not isinstance(s, str):
                continue
            try:
                d = parse_dependency(s, allow_alternatives=f not in ("conflicts", "replaces"))
            except DepError as e:
                res.error(_ptr(f, i), str(e))
                continue
            for alt in d.alternatives:
                if alt.target == pkg_id and f in ("depends", "recommends", "conflicts"):
                    res.warn(_ptr(f, i), f"package refers to itself in {f}")
    provides = m.get("provides")
    if isinstance(provides, list):
        seen_prov: set[str] = set()
        for i, s in enumerate(provides):
            if not isinstance(s, str):
                continue
            try:
                p = parse_provide(s)
            except DepError as e:
                res.error(_ptr("provides", i), str(e))
                continue
            if p.target in seen_prov:
                res.error(_ptr("provides", i), f"duplicate provide target {p.target!r}")
            seen_prov.add(p.target)
            if p.target == pkg_id:
                res.warn(_ptr("provides", i), "a package does not need to provide its own ID")
    if isinstance(m.get("replaces"), list):
        conflict_targets: set[str] = set()
        for s in m.get("conflicts") or []:
            try:
                conflict_targets.update(a.target for a in parse_dependency(s).alternatives)
            except (DepError, TypeError):
                pass
        for i, s in enumerate(m["replaces"]):
            try:
                t = parse_dependency(s).alternatives[0].target
            except (DepError, TypeError):
                continue
            if t not in conflict_targets:
                res.warn(_ptr("replaces", i), f"replaces {t!r} without a matching conflicts entry")

    # options
    for name, opt in options.items():
        if not isinstance(opt, dict):
            continue
        if opt.get("type") == "enum":
            values = opt.get("values") or []
            if opt.get("default") not in values:
                res.error(_ptr("options", name, "default"), "enum default must be one of 'values'")

    # variants
    if variant_list:
        seen: set[str] = set()
        for i, v in enumerate(variant_list):
            if not isinstance(v, dict):
                continue
            vid = v.get("id")
            if vid in seen:
                res.error(_ptr("variants", i, "id"), f"duplicate variant id {vid!r}")
            if isinstance(vid, str):
                seen.add(vid)
            if "when" in v:
                _cond(
                    res, _ptr("variants", i, "when"), v["when"], options, None, allow_variant=False
                )
        if all(isinstance(v, dict) and "when" in v for v in variant_list):
            res.warn(
                "/variants", "every variant has a 'when'; no fallback variant for unknown hardware"
            )

    if "requires" in m:
        _cond(res, "/requires", m["requires"], options, variant_ids)

    # sources
    sources: dict[str, dict[str, Any]] = {}
    lic_raw = m.get("license")
    lic: dict[str, Any] = lic_raw if isinstance(lic_raw, dict) else {}
    for i, s in enumerate(m.get("sources") or []):
        if not isinstance(s, dict):
            continue
        sid = s.get("id")
        if isinstance(sid, str):
            if sid in sources:
                res.error(_ptr("sources", i, "id"), f"duplicate source id {sid!r}")
            sources[sid] = s
        sk = s.get("kind")
        if sk == "repo":
            if lic.get("redistributable") is not True:
                res.error(
                    _ptr("sources", i), "repo-hosted sources require license.redistributable = true"
                )
            sha = s.get("sha256")
            if isinstance(sha, str) and s.get("path") != f"artifacts/{sha[:2]}/{sha}":
                res.warn(
                    _ptr("sources", i, "path"), "repo path is normally artifacts/<aa>/<sha256>"
                )
            path = s.get("path")
            if isinstance(path, str) and (path.startswith("/") or ".." in path.split("/")):
                res.error(_ptr("sources", i, "path"), "repo path must be relative without '..'")
        if sk == "user" and isinstance(s.get("match"), dict):
            _check_match(res, _ptr("sources", i, "match"), s["match"], m.get("game"))
        if "when" in s:
            _cond(res, _ptr("sources", i, "when"), s["when"], options, variant_ids)
        if kind in ("meta", "external") and sk not in ("none", None):
            res.error(_ptr("sources", i), f"{kind} packages have no sources (only kind 'none')")

    # probes
    probes = m.get("probes")
    if kind == "external":
        if not probes:
            res.error("/probes", "external packages need at least one probe")
    elif probes:
        res.error("/probes", "probes are only allowed for kind 'external'")
    for i, p in enumerate(probes or []):
        if not isinstance(p, dict):
            continue
        if "file" in p:
            _check_dest(res, _ptr("probes", i, "file"), p["file"], {})
        if isinstance(p.get("version"), str):
            try:
                parse_constraint(p["version"])
            except DepError as e:
                res.error(_ptr("probes", i, "version"), str(e))

    # install recipe
    steps = m.get("install") or []
    if kind in ("meta", "external") and steps:
        res.error("/install", f"{kind} packages have no install steps")
    _check_steps(res, steps, sources, options, variant_ids)

    # game object
    game = m.get("game")
    if kind == "game" and game is None:
        res.error("/game", "packages of kind 'game' need a 'game' object (SPEC-006 §3)")
    if game is not None and kind != "game":
        res.error("/game", "only packages of kind 'game' carry a 'game' object")
    if isinstance(pkg_id, str) and pkg_id.startswith("game:") and kind != "game":
        res.warn("/kind", "game: packages should have kind 'game'")
    if isinstance(game, dict):
        _check_game(res, game)

    if "quality" not in m:
        res.warn("/quality", "no 'quality'; build tools publish only tested/published releases")
    del structural_ok


def _cond(
    res: ValidationResult,
    path: str,
    cond: Any,
    options: dict[str, Any],
    variants: list[str] | None,
    allow_variant: bool = True,
) -> None:
    try:
        validate_condition(cond, options, variants, allow_variant=allow_variant)
    except ConditionError as e:
        res.error(path, str(e))


def _check_match(res: ValidationResult, path: str, match: dict[str, Any], game: Any) -> None:
    for j, pat in enumerate(match.get("filename") or []):
        try:
            check_pattern(pat)
        except PathError as e:
            res.error(_ptr(path.lstrip("/"), "filename", j), str(e))
    for j, cp in enumerate(match.get("contains") or []):
        try:
            check_source_path(cp)
        except PathError as e:
            res.error(f"{path}/contains/{j}", str(e))
    slave = match.get("slave")
    if isinstance(slave, dict) and isinstance(slave.get("path"), str):
        try:
            check_source_path(slave["path"])
        except PathError as e:
            res.error(f"{path}/slave/path", str(e))
    ds = match.get("dataset")
    if isinstance(ds, str):
        known = _dataset_ids(game)
        if ds not in known:
            res.error(f"{path}/dataset", f"unknown data set {ds!r} (known: {sorted(known)})")


def _dataset_ids(game: Any) -> set[str]:
    ids: set[str] = set()
    if isinstance(game, dict):
        for ed in game.get("editions") or []:
            if not isinstance(ed, dict):
                continue
            for ds in ed.get("datasets") or []:
                if isinstance(ds, dict) and isinstance(ds.get("id"), str):
                    ids.add(ds["id"])
                    ids.add(f"{ed.get('id')}/{ds['id']}")
    return ids


def _check_game(res: ValidationResult, game: dict[str, Any]) -> None:
    genres = load_genres()
    for i, g in enumerate(game.get("genres") or []):
        if isinstance(g, str) and g not in genres:
            res.warn(f"/game/genres/{i}", f"genre {g!r} is not in schemas/game-genres.txt")
    for i, lang in enumerate(game.get("languages") or []):
        if isinstance(lang, str) and lang not in ISO639_1:
            res.error(f"/game/languages/{i}", f"{lang!r} is not an ISO 639-1 code")
    for e, ed in enumerate(game.get("editions") or []):
        if isinstance(ed, dict):
            for j, lang in enumerate(ed.get("languages") or []):
                if isinstance(lang, str) and lang not in ISO639_1:
                    res.error(
                        f"/game/editions/{e}/languages/{j}", f"{lang!r} is not an ISO 639-1 code"
                    )
            for d, ds in enumerate(ed.get("datasets") or []):
                for f, fp in enumerate(
                    ds.get("fingerprints") or [] if isinstance(ds, dict) else []
                ):
                    if isinstance(fp, dict) and isinstance(fp.get("path"), str):
                        try:
                            check_source_path(fp["path"])
                        except PathError as ex:
                            res.error(
                                f"/game/editions/{e}/datasets/{d}/fingerprints/{f}/path", str(ex)
                            )
    known = {i.split("/")[-1] for i in _dataset_ids(game)}
    wh = game.get("whdload")
    if isinstance(wh, dict):
        for s, slave in enumerate(wh.get("slaves") or []):
            if not isinstance(slave, dict):
                continue
            if isinstance(slave.get("path"), str):
                try:
                    check_source_path(slave["path"])
                except PathError as ex:
                    res.error(f"/game/whdload/slaves/{s}/path", str(ex))
            for k, ds in enumerate(slave.get("datasets") or []):
                if ds not in known:
                    res.error(f"/game/whdload/slaves/{s}/datasets/{k}", f"unknown data set {ds!r}")
    ids = game.get("ids")
    if isinstance(ids, dict):
        for k, v in ids.items():
            if isinstance(v, str) and "\n" in v:
                res.error(f"/game/ids/{k}", "identifier contains a line feed")


def _check_steps(
    res: ValidationResult,
    steps: list[Any],
    sources: dict[str, dict[str, Any]],
    options: dict[str, Any],
    variant_ids: list[str],
) -> None:
    produced_files: set[str] = set()
    produced_trees: list[str] = []  # destination keys of copy_tree/copy_glob (contents unknown)
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        op = step.get("op")
        sp = _ptr("install", i)
        if op in RESERVED_OPS:
            res.error(sp, f"operation {op!r} is reserved for future format revisions")
            continue
        if op not in KNOWN_OPS:
            res.error(sp, f"unknown operation {op!r}")
            continue
        when = step.get("when")
        if when is not None:
            _cond(res, sp + "/when", when, options, variant_ids)
        if op in SOURCE_OPS:
            sid = step.get("source")
            src = sources.get(sid) if isinstance(sid, str) else None
            if src is None:
                res.error(sp + "/source", f"unknown source {sid!r}")
            elif src.get("kind") == "none":
                res.error(sp + "/source", f"source {sid!r} has kind 'none'")
            elif "when" in src:
                if not _when_covers(when, src["when"]):
                    res.error(
                        sp + "/when",
                        f"step uses conditional source {sid!r}; it must carry the same 'when' "
                        "or an 'all' containing it (SPEC-001 §7)",
                    )
            if isinstance(step.get("from"), str):
                # "." = root of the extracted source tree (copy_tree/copy_glob only, D-029)
                if not (op in ("copy_tree", "copy_glob") and step["from"] == "."):
                    try:
                        check_source_path(step["from"])
                    except PathError as e:
                        res.error(sp + "/from", str(e))
        for pk in ("pattern",):
            if isinstance(step.get(pk), str):
                try:
                    check_pattern(step[pk])
                except PathError as e:
                    res.error(f"{sp}/{pk}", str(e))
        for j, pat in enumerate(step.get("exclude") or []):
            try:
                check_pattern(pat)
            except PathError as e:
                res.error(f"{sp}/exclude/{j}", str(e))
        if op in ("copy", "install_config"):
            d = _check_dest(res, sp + "/to", step.get("to"), options, trailing=(op == "copy"))
            if d is not None:
                frm = step.get("from")
                if (d.trailing_slash or d.is_bare_root()) and isinstance(frm, str):
                    produced_files.add(d.child_key(frm.split("/")[-1]))
                elif d.trailing_slash or d.is_bare_root():
                    pass
                else:
                    produced_files.add(d.key())
        elif op in ("copy_tree", "copy_glob"):
            d = _check_dest(res, sp + "/to", step.get("to"), options)
            if d is not None:
                produced_trees.append(d.key())
        elif op in ("mkdir", "remove_owned"):
            _check_dest(res, sp + "/path", step.get("path"), options)
        elif op in ("set_protection", "set_comment"):
            d = _check_dest(res, sp + "/path", step.get("path"), options)
            if d is not None:
                k = d.key()
                under_tree = any(
                    k.startswith(t + ("/" if not t.endswith("|") else "")) for t in produced_trees
                )
                if k not in produced_files and not under_tree:
                    res.error(sp + "/path", f"{op} must name a file produced by an earlier step")
            if op == "set_protection" and isinstance(step.get("protection"), str):
                prot = step["protection"]
                if len(set(prot)) != len(prot):
                    res.error(sp + "/protection", "duplicate protection flag")
            if op == "set_comment" and isinstance(step.get("comment"), str):
                c = step["comment"]
                if len(c.encode("latin-1", errors="replace")) > 79 or any(ord(ch) < 32 for ch in c):
                    res.error(
                        sp + "/comment", "comment must be ≤ 79 bytes without control characters"
                    )


def _when_covers(step_when: Any, source_when: Any) -> bool:
    if step_when is None:
        return False
    want = canonical_condition(source_when)
    if canonical_condition(step_when) == want:
        return True
    if isinstance(step_when, dict) and isinstance(step_when.get("all"), list):
        return any(canonical_condition(c) == want for c in step_when["all"])
    return False


def validate_manifest_file(path: Path) -> tuple[dict[str, Any] | None, ValidationResult]:
    try:
        obj = load_strict(path)
    except (JsonError, OSError) as e:
        res = ValidationResult()
        res.error("", str(e))
        return None, res
    return obj, validate_manifest(obj)


def parse_manifest_bytes(data: bytes) -> tuple[dict[str, Any] | None, ValidationResult]:
    try:
        obj = loads_strict(data)
    except JsonError as e:
        res = ValidationResult()
        res.error("", str(e))
        return None, res
    return obj, validate_manifest(obj)


def quality_rank(q: str | None) -> int:
    return QUALITY_ORDER.index(q) if q in QUALITY_ORDER else -1

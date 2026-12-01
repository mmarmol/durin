"""Entity absorption: merge two entity pages into one canonical.

When the dream detects that two pages refer to the same identity (aliases overlap,
identifier overlap, or LLM judgment), one is absorbed into the other:

- Canonical: receives merged aliases + identifiers + body section.
- Absorbed: moved to ``memory/archive/entities/<type>/<absorbed_slug>.md``
  with frontmatter ``archived_into: <type>:<canonical_slug>`` for
  traceability (archive is top-level, not nested).
- Alias index drops the absorbed entity_ref (and any aliases unique
  to it become aliases of the canonical via the merged frontmatter).
- Vector index drops the absorbed entity row.

Designed to be safe to re-run: if the absorbed file is already
archived, ``absorb()`` is a no-op and returns the prior commit SHA
when reconstructible (else None).

This is **structural** absorption, not the temporal lifecycle —
no entries are dropped, just remapped. The whole
archive subfolder remains git-tracked, navigable, and accessible via
``durin memory expand``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from durin.memory.aliases_index import AliasIndex
from durin.memory.entity_page import EntityPage
from durin.memory.field_provenance import coerce_relation_prov
from durin.utils.git_repo import GitRepo

__all__ = [
    "AbsorptionError",
    "EntityAbsorption",
    "MergeCandidate",
]

logger = logging.getLogger(__name__)

# Row-block size for the in-memory neighbour search of the semantic walk.
_WALK_BLOCK_ROWS = 256


class AbsorptionError(Exception):
    """Raised when absorption can't proceed (missing files, conflicting state)."""


@dataclass
class MergeCandidate:
    """A pair of entities that might be the same identity.

    ``shared_aliases`` is the deterministic alias-overlap signal (empty for a
    purely semantic candidate). ``distance`` is the embedding L2 distance when
    the pair came from semantic recall (None for alias-overlap pairs)."""

    refs: tuple[str, str]
    shared_aliases: list[str] = field(default_factory=list)
    distance: float | None = None
    # For a semantic candidate: whether the two names show structural
    # overlap (see ``names_overlap``); None for alias-overlap pairs.
    name_overlap: bool | None = None


def name_forms(ref: str, page: "EntityPage") -> list[str]:
    """The ways an entity is written — slug, name, aliases — each reduced by
    :func:`slugify_name` (NFC, transliteration, lowercase, one separator),
    so accents, scripts and punctuation do not hide an overlap. A form that
    reduces to nothing (an emoji alias, punctuation) is dropped —
    ``slugify_name`` returns its ``"unnamed"`` sentinel for those."""
    from durin.memory.entities import slugify_name

    raw = [ref.split(":", 1)[1] if ":" in ref else ref, page.name or "", *(page.aliases or [])]
    out: list[str] = []
    for f in raw:
        if not f:
            continue
        s = slugify_name(f)
        if s and s != "unnamed":
            out.append(s)
    return out


def names_overlap(forms_a: list[str], forms_b: list[str]) -> bool:
    """Structural name evidence between two entities.

    True when they share a name token of three or more characters, or a
    token that is the whole of one side's name (an acronym: ``hp`` /
    ``hp-inc``, ``s3`` / ``aws-s3``), or one side's compact form is a
    contiguous run of the other side's tokens (``email-flow`` /
    ``emailflow``, ``auto-filling`` / ``mxhero-autofilling-system``). A
    two-letter word shared between two longer names, or a substring that
    crosses token boundaries, is not evidence. No vocabulary list.
    """
    ta = [f.split("_") for f in forms_a]
    tb = [f.split("_") for f in forms_b]
    whole_a = {f for f in forms_a if "_" not in f}
    whole_b = {f for f in forms_b if "_" not in f}
    toks_a = {t for ts in ta for t in ts if t}
    toks_b = {t for ts in tb for t in ts if t}
    shared = toks_a & toks_b
    if any(len(t) >= 3 or t in whole_a or t in whole_b for t in shared):
        return True

    def runs(tokens: list[str]) -> set[str]:
        return {"".join(tokens[i:j]) for i in range(len(tokens)) for j in range(i + 1, len(tokens) + 1)}

    compact_a = {f.replace("_", "") for f in forms_a if len(f.replace("_", "")) >= 3}
    compact_b = {f.replace("_", "") for f in forms_b if len(f.replace("_", "")) >= 3}
    runs_a = set().union(*(runs(ts) for ts in ta)) if ta else set()
    runs_b = set().union(*(runs(ts) for ts in tb)) if tb else set()
    return bool(compact_a & runs_b) or bool(compact_b & runs_a)


class EntityAbsorption:
    """Coordinates merge detection + absorption + cleanup across indexes."""

    def __init__(
        self,
        workspace: Path,
        *,
        alias_index: AliasIndex | None = None,
        git_repo: GitRepo | None = None,
        vector_index: object | None = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.memory_root = self.workspace / "memory"
        self.entities_root = self.memory_root / "entities"
        self._alias_index = alias_index
        self._git_repo = git_repo
        self._vector_index = vector_index

    # ------------------------------------------------------------------
    # detect
    # ------------------------------------------------------------------

    def find_candidates(self) -> list[MergeCandidate]:
        """Return pairs of entities that share at least one alias.

        v1 signal: alias_index keys that point to >1 entity_ref. Each
        such key contributes a candidate per pair of refs. Ordering:
        candidates with more shared aliases come first (stronger signal).

        Only refs that own a page are paired. The alias index also holds
        the raw ``entities:`` refs entries were written with — spellings
        such as ``person:Ada Lovelace`` next to the page
        ``person:ada-lovelace`` — which search needs but which have no page
        to merge into or out of.
        """
        idx = self._get_alias_index()
        has_page: dict[str, bool] = {}

        def _owns_page(ref: str) -> bool:
            if ref not in has_page:
                type_, _, slug = ref.partition(":")
                has_page[ref] = bool(type_ and slug) and (
                    self.entities_root / type_ / f"{slug}.md"
                ).is_file()
            return has_page[ref]

        # Group: pair (sorted) → list of shared alias strings.
        pairs: dict[tuple[str, str], list[str]] = {}
        for alias, refs in [(k, idx.lookup(k)) for k in idx.keys()]:
            refs = [r for r in refs if _owns_page(r)]
            if len(refs) < 2:
                continue
            for i in range(len(refs)):
                for j in range(i + 1, len(refs)):
                    a, b = sorted([refs[i], refs[j]])
                    pairs.setdefault((a, b), []).append(alias)

        out = [
            MergeCandidate(refs=pair, shared_aliases=sorted(set(aliases)))
            for pair, aliases in pairs.items()
        ]
        out.sort(key=lambda c: (-len(c.shared_aliases), c.refs))
        return out

    def find_semantic_candidates(
        self,
        vector_index: object,
        *,
        distance_threshold: float,
        top_k: int = 5,
        name_gate: str = "off",
    ) -> list[MergeCandidate]:
        """Embedding-near same-type entity pairs, for pairs that alias overlap
        misses (same thing, different name).

        The vectors come from the index in one bulk read
        (``entity_page_vectors``: the passage embedding stored for every
        entity page), so nothing is re-embedded for a page the index already
        holds; a page the index lacks (written since the last index pass) is
        embedded now, as a passage, so the walk stays complete. Nearest
        neighbours are then computed in memory, per entity type: each page's
        ``top_k`` closest same-type pages within ``distance_threshold``
        (squared L2 — the ``_distance`` LanceDB reports), deduped so a pair
        keeps its closest distance. Pages are compared passage-to-passage,
        the symmetric measure for "are these two pages the same thing".

        ``name_gate`` uses the structural name signal (:func:`names_overlap`,
        computed from the pages this walk already parsed, so it costs no
        extra I/O): ``"off"`` orders by distance only; ``"prioritize"`` puts
        pairs whose names overlap first, then the rest by distance, so a
        budgeted consumer spends its judge calls on the likelier duplicates
        first without ever excluding a different-name duplicate;
        ``"require"`` drops pairs without name overlap. Every candidate
        carries ``name_overlap`` so the signal can be measured against the
        judge's verdicts.
        """
        import numpy as np

        from durin.memory.entity_page import EntityPage
        from durin.memory.vector_index import VectorIndex

        if name_gate not in ("off", "prioritize", "require"):
            raise ValueError(f"name_gate must be off, prioritize or require, not {name_gate!r}")
        if not self.entities_root.is_dir():
            return []
        pages: list[tuple[str, EntityPage]] = []
        forms: dict[str, list[str]] = {}
        for md in sorted(self.entities_root.rglob("*.md")):
            if "archive" in md.relative_to(self.entities_root).parts:
                continue
            page = EntityPage.from_file(md)
            if page is None:
                continue
            self_ref = f"{page.type}:{EntityPage.slug_from_path(md)}"
            forms[self_ref] = name_forms(self_ref, page)
            pages.append((self_ref, page))
        if len(pages) < 2:
            return []
        try:
            vectors: dict[str, list[float]] = dict(vector_index.entity_page_vectors())
            missing = [(ref, page) for ref, page in pages if ref not in vectors]
            if missing:
                texts = [
                    VectorIndex._compose_entity_page_text(
                        name=page.name, aliases=list(page.aliases), body=page.body or "",
                        attributes=page.attributes, relations=page.relations)
                    for _, page in missing
                ]
                for (ref, _), vec in zip(missing, vector_index.embed_passages(texts)):
                    vectors[ref] = vec
        except Exception as exc:  # noqa: BLE001 — semantic recall is best-effort
            logger.warning("semantic candidate walk skipped: %s", exc)
            return []

        pairs: dict[tuple[str, str], float] = {}
        by_type: dict[str, list[str]] = {}
        for ref, _ in pages:
            if ref in vectors:
                by_type.setdefault(ref.split(":", 1)[0], []).append(ref)
        for refs in by_type.values():
            if len(refs) < 2:
                continue
            try:
                matrix = np.asarray([vectors[r] for r in refs], dtype=np.float32)
            except ValueError:
                # Ragged rows: a freshly embedded page's dimension differs from
                # the stored ones (provider changed under the index). The
                # index's own guard reports that on the next write; skip here.
                continue
            if matrix.ndim != 2:
                continue
            k = min(top_k, len(refs) - 1)
            norms = np.einsum("ij,ij->i", matrix, matrix)
            # Row blocks bound the distance matrix to block × n floats, so a
            # type with thousands of pages never materialises n × n at once.
            for start in range(0, len(refs), _WALK_BLOCK_ROWS):
                block = matrix[start:start + _WALK_BLOCK_ROWS]
                dist = norms[start:start + _WALK_BLOCK_ROWS, None] + norms[None, :] - 2.0 * (block @ matrix.T)
                np.maximum(dist, 0.0, out=dist)
                for offset in range(dist.shape[0]):
                    i = start + offset
                    row = dist[offset]
                    row[i] = np.inf  # a page is its own nearest neighbour
                    for j in np.argpartition(row, k - 1)[:k]:
                        d = float(row[j])
                        if d > distance_threshold:
                            continue
                        key = tuple(sorted((refs[i], refs[j])))
                        if key not in pairs or d < pairs[key]:
                            pairs[key] = d
        out: list[MergeCandidate] = []
        for key, d in pairs.items():
            overlap = None
            if name_gate != "off":
                fa, fb = forms.get(key[0]), forms.get(key[1])
                overlap = bool(fa and fb and names_overlap(fa, fb))
                if name_gate == "require" and not overlap:
                    continue
            out.append(MergeCandidate(refs=key, shared_aliases=[], distance=d,
                                      name_overlap=overlap))
        if name_gate == "prioritize":
            out.sort(key=lambda c: (0 if c.name_overlap else 1,
                                    c.distance if c.distance is not None else 1.0, c.refs))
        else:
            out.sort(key=lambda c: (c.distance if c.distance is not None else 1.0, c.refs))
        return out

    # ------------------------------------------------------------------
    # absorb
    # ------------------------------------------------------------------

    def absorb(
        self,
        canonical: str,
        absorbed: str,
        *,
        reason: str = "",
        judge_reasoning: str | None = None,
        judge_confidence: int | None = None,
    ) -> str | None:
        """Merge ``absorbed`` into ``canonical``. Returns commit SHA or None.

        Steps:
        1. Load both pages from disk.
        2. Merge aliases + identifiers + body into canonical.
        3. Write updated canonical.
        4. Move absorbed file to ``memory/archive/entities/<type>/<absorbed_slug>.md``.
        5. Stamp absorbed file's frontmatter with ``archived_into`` /
           ``archived_at`` / ``archived_reason``.
        6. Commit both changes in one git operation.
        7. Refresh alias_index (canonical) and remove absorbed entity_ref.
        8. Remove absorbed from vector_index (if provided).
        9. Re-upsert canonical to vector_index with the merged body
           (without this the canonical's embedding still corresponds
           to its pre-merge body, so semantic search returns stale results).

        ``judge_reasoning`` and ``judge_confidence`` are optional metadata
        from the auto-absorb path. When provided they are
        recorded in the commit body + trailers so
        ``durin memory history`` shows why the merge happened. The
        ``reason`` field stays short (e.g. ``"auto"``) for the trailer;
        ``judge_reasoning`` carries the full LLM justification.

        Idempotent: if absorbed file already lives in archive, return None.
        """
        canonical_type, canonical_slug = _split_ref(canonical)
        absorbed_type, absorbed_slug = _split_ref(absorbed)

        canonical_path = self.entities_root / canonical_type / f"{canonical_slug}.md"
        absorbed_path = self.entities_root / absorbed_type / f"{absorbed_slug}.md"

        if not canonical_path.exists():
            raise AbsorptionError(f"canonical page missing: {canonical_path}")
        if not absorbed_path.exists():
            # Maybe already archived? Top-level archive layout:
            #   memory/archive/entities/<type>/<slug>.md
            archive_target = (
                self.workspace / "memory" / "archive" / "entities"
                / absorbed_type / f"{absorbed_slug}.md"
            )
            if archive_target.exists():
                logger.info("absorb: %s already archived; no-op", absorbed)
                return None
            raise AbsorptionError(f"absorbed page missing: {absorbed_path}")

        # Compute the merge as in-memory content
        # (canonical merged + absorbed archived) and commit all file ops
        # in ONE plumbing+CAS commit — NO porcelain working-tree staging. This
        # makes the refine resilient to the ref-lock contention memory_writer's
        # CAS creates, and removes the working-tree race (memory_writer's ff vs
        # porcelain add) that was silently losing merges under concurrency.
        # The commit carries the bytes every change was derived from, so a
        # concurrent write to any of those files (the agent updating the
        # canonical, a hand edit of a page that points at the absorbed one)
        # is detected and the merge recomputed instead of overwriting it.
        from datetime import datetime, timezone

        from durin.memory.archive import _annotate_frontmatter
        from durin.memory.entity_rename import _rewrite_page_relations, collect_ref_rewrites
        from durin.memory.memory_writer import StaleContentError, write_files_cas

        canonical_rel = f"entities/{canonical_type}/{canonical_slug}.md"
        absorbed_rel = f"entities/{absorbed_type}/{absorbed_slug}.md"
        archive_rel = f"archive/entities/{absorbed_type}/{absorbed_slug}.md"
        for attempt in range(3):
            try:
                canonical_raw = canonical_path.read_bytes()
                absorbed_raw = absorbed_path.read_bytes()
            except FileNotFoundError as exc:
                raise AbsorptionError(f"page vanished while merging: {exc}") from exc
            canonical_page = EntityPage.from_text(canonical_raw.decode("utf-8"))
            absorbed_page = EntityPage.from_text(absorbed_raw.decode("utf-8"))
            if canonical_page is None or absorbed_page is None:
                raise AbsorptionError(
                    f"could not parse one or both pages "
                    f"(canonical_parsed={canonical_page is not None}, "
                    f"absorbed_parsed={absorbed_page is not None})"
                )

            merged = _merge_pages(canonical_page, absorbed_page, absorbed_ref=absorbed)
            # Inbound references to the absorbed key (other pages' relations,
            # entry entity tags, earlier archives pointing at it) are redirected
            # to the canonical in this same commit; otherwise they would point at
            # a page that now only exists in the archive. An edge between the two
            # merged pages becomes a self-edge and is dropped.
            _rewrite_page_relations(merged, absorbed, canonical, canonical)
            merged.relations = [r for r in merged.relations if r.get("to") != canonical]
            # The archive path is not part of the expectation: archives are
            # only written by merges, and an earlier copy there (a slug merged
            # before, an unmerge whose restore was never committed) is replaced
            # exactly as before.
            expect: dict[str, bytes | None] = {
                canonical_rel: canonical_raw, absorbed_rel: absorbed_raw,
            }
            redirects = collect_ref_rewrites(
                self.workspace, absorbed, canonical,
                skip={canonical_rel, absorbed_rel, archive_rel},
                originals=expect,
            )
            archived_md = _annotate_frontmatter(
                absorbed_raw.decode("utf-8"),
                archived_at=datetime.now(timezone.utc).isoformat(),
                archived_into=canonical,
                reason=reason or None,
            )

            # Preserve the subject / body / trailers shape so `durin memory history`
            # still parses the absorb metadata out of the commit message.
            msg = [f"Absorb {absorbed} into {canonical}", "",
                   f"Merged {absorbed} into {canonical}. Reason: {reason or '(unspecified)'}.",
                   f"Absorbed page moved to archive/entities/{absorbed_type}/{absorbed_slug}.md."]
            if judge_reasoning:
                msg += ["", "Judge reasoning:", judge_reasoning.strip()]
            if redirects:
                msg += ["", f"Redirected {len(redirects)} referencing file(s) to {canonical}."]
            msg += ["", f"Absorbed: {absorbed}", f"Into: {canonical}",
                    f"Reason: {reason or 'alias overlap'}"]
            if judge_confidence is not None:
                msg.append(f"Judge-Confidence: {int(judge_confidence)}")

            try:
                sha = write_files_cas(
                    self.workspace,
                    {
                        **redirects,
                        canonical_rel: merged.to_markdown().encode("utf-8"),
                        absorbed_rel: None,
                        archive_rel: archived_md.encode("utf-8"),
                    },
                    message="\n".join(msg),
                    author=b"durin-dream <dream@durin.local>",
                    expect=expect,
                )
                break
            except StaleContentError:
                if attempt == 2:
                    raise
                logger.info("absorb %s: a file changed while merging; recomputing", absorbed)
        try:
            from durin.memory.refine_dream import rekey_ref_in_stores
            rekey_ref_in_stores(self.workspace, absorbed, canonical,
                                keep_old_tombstones=True)
        except Exception as exc:  # noqa: BLE001 — side stores are best-effort
            logger.warning("absorb: side-store rekey failed for %s: %s", absorbed, exc)
        try:
            from durin.memory.entity_rename import redirect_entry_refs
            redirect_entry_refs(self.workspace, absorbed, canonical)
        except Exception as exc:  # noqa: BLE001 — entry tags are best-effort
            logger.warning("absorb: entry tag redirect failed for %s: %s", absorbed, exc)

        # 7: alias_index — refresh canonical, drop absorbed entity_ref
        # In-memory only: no save() to disk.
        idx = self._get_alias_index()
        idx.refresh_for(merged, slug=canonical_slug)
        idx.remove(absorbed)

        # 8 + 9: vector_index — drop absorbed page row AND re-upsert
        # canonical with the merged body. The canonical's content changed
        # in step 2-3; without re-upsert the
        # embedding still corresponds to the pre-merge body and
        # `memory_search` returns stale results. Both ops best-effort:
        # markdown is the source of truth, vectors are derivable.
        if self._vector_index is not None:
            try:
                self._vector_index.delete_by_id(absorbed)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "absorb: vector index delete failed for %s: %s",
                    absorbed, exc,
                )
            try:
                self._vector_index.upsert_entity_page(
                    entity_ref=canonical,
                    name=merged.name,
                    aliases=list(merged.aliases),
                    body=merged.body,
                    path=canonical_path,
                    attributes=dict(merged.attributes),
                    relations=list(merged.relations),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "absorb: vector index canonical re-upsert failed for %s: %s",
                    canonical, exc,
                )

        return sha

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _get_alias_index(self) -> AliasIndex:
        # Injected index (tests) takes precedence; otherwise resolve the
        # workspace-shared instance from durin.memory.aliases_cache.
        # The shared map is mutated in place by refresh_for
        # and remove during absorb(), so memory_search and the refine pass
        # see those writes immediately.
        if self._alias_index is not None:
            return self._alias_index
        from durin.memory.aliases_cache import get_shared_alias_index

        return get_shared_alias_index(self.memory_root)

    def _get_git_repo(self) -> GitRepo:
        if self._git_repo is None:
            self._git_repo = GitRepo(
                self.memory_root,
                default_author="durin-dream",
                default_email="dream@durin.local",
            )
        return self._git_repo


# ---------------------------------------------------------------------------
# Page merge — deterministic v1
# ---------------------------------------------------------------------------


def _merge_pages(
    canonical: EntityPage,
    absorbed: EntityPage,
    *,
    absorbed_ref: str,
) -> EntityPage:
    """Union aliases + identifiers, append absorbed body to canonical.

    v1 deterministic. The dream LLM can do smarter content merges by
    invoking the refine absorb-judge with both pages as context — that's an
    opt-in path the caller controls. This function always succeeds and
    preserves content.
    """
    # Aliases: union (canonical first, then unseen from absorbed),
    # including the absorbed page's display name as alias (so the
    # canonical can be found by the absorbed's name).
    seen_aliases: set[str] = set()
    merged_aliases: list[str] = []
    for a in list(canonical.aliases) + [absorbed.name] + list(absorbed.aliases):
        if a and a not in seen_aliases:
            seen_aliases.add(a)
            merged_aliases.append(a)

    # Identifiers and other emergent fields: union when possible.
    merged_extra: dict = dict(canonical.extra)
    _archive_markers = {
        "archived_into", "archived_at", "archived_reason",
        # Legacy names — still skipped on merge for back-compat with
        # archives written before the field rename.
        "absorbed_into", "absorbed_at", "absorbed_reason",
    }
    for key, value in absorbed.extra.items():
        if key in _archive_markers:
            # Don't propagate archive markers from a previously-absorbed
            # ancestor into the canonical (would confuse the trail).
            continue
        existing = merged_extra.get(key)
        if existing is None:
            merged_extra[key] = value
        elif isinstance(existing, list) and isinstance(value, list):
            seen = set(existing)
            merged_extra[key] = existing + [v for v in value if v not in seen]
        elif isinstance(existing, dict) and isinstance(value, dict):
            combined = dict(existing)
            for sub_k, sub_v in value.items():
                if sub_k not in combined:
                    combined[sub_k] = sub_v
            merged_extra[key] = combined
        # Otherwise: keep canonical's value (don't overwrite scalars).

    # Body: append a clearly-labeled section.
    section_header = f"\n\n## Absorbed from {absorbed_ref}\n\n"
    canonical_body = (canonical.body or "").rstrip("\n")
    absorbed_body = (absorbed.body or "").strip()
    if absorbed_body:
        new_body = canonical_body + section_header + absorbed_body + "\n"
    else:
        new_body = canonical_body + "\n"

    # relations: union, dedup by (to, type). The new model carries the entity
    # graph here, so dropping these silently disconnected merged entities (G1).
    merged_relations = [dict(r) for r in canonical.relations]
    seen_rel = {(r.get("to"), r.get("type")) for r in merged_relations}
    for r in absorbed.relations:
        key = (r.get("to"), r.get("type"))
        if key not in seen_rel:
            seen_rel.add(key)
            merged_relations.append(dict(r))

    # attributes: union; the canonical (survivor) wins on a key conflict.
    # (User-managed pages are never merged — the agent skips user-authored pages — so this can't
    # clobber a user attribute.)
    merged_attributes = dict(absorbed.attributes)
    merged_attributes.update(canonical.attributes)
    # The pin flag is the exception: it is decided as one fact with its
    # provenance entry (set further down), so a pinned rule absorbed into a
    # page that is not pinned stays in the prompt.
    from durin.memory.pins import PIN_KEY, merged_pin
    pin = merged_pin(canonical, absorbed)
    if pin is not None:
        merged_attributes[PIN_KEY] = pin[0]

    # derived_from: union+dedup, canonical order first. The field is NOT
    # carried via `extra` (it's a known kwarg), so it must be passed explicitly
    # to the constructor below or it would be silently dropped.
    merged_derived_from = list(canonical.derived_from or [])
    seen_df = set(merged_derived_from)
    for d in (absorbed.derived_from or []):
        if d not in seen_df:
            seen_df.add(d)
            merged_derived_from.append(d)

    # provenance: keep canonical's; fold in absorbed's entries for keys
    # canonical didn't already have. All three field provenances are now
    # key-addressed (attributes by key, relations by (to,type) — Q1,
    # derived_from by ref) so the fold is a uniform setdefault, no re-indexing.
    merged_prov: dict = dict(canonical.provenance) if canonical.provenance else {}
    attr_prov = dict(merged_prov.get("attributes") or {})
    for k, entry in ((absorbed.provenance or {}).get("attributes") or {}).items():
        attr_prov.setdefault(k, entry)
    if pin is not None:
        if pin[1] is not None:
            attr_prov[PIN_KEY] = pin[1]
        else:
            attr_prov.pop(PIN_KEY, None)
    if attr_prov:
        merged_prov["attributes"] = attr_prov

    # relations provenance (bug fix, item B): previously dropped entirely on
    # merge. Both sides are (to,type)-keyed dicts; fold them, canonical wins on
    # a key conflict.
    rel_prov = coerce_relation_prov((canonical.provenance or {}).get("relations"))
    absorbed_rel_prov = coerce_relation_prov((absorbed.provenance or {}).get("relations"))
    for k, entry in absorbed_rel_prov.items():
        rel_prov.setdefault(k, entry)
    if rel_prov:
        merged_prov["relations"] = rel_prov

    # derived_from provenance: ref-keyed; canonical wins.
    df_prov = dict(merged_prov.get("derived_from") or {})
    for ref, entry in ((absorbed.provenance or {}).get("derived_from") or {}).items():
        df_prov.setdefault(ref, entry)
    if df_prov:
        merged_prov["derived_from"] = df_prov

    return EntityPage(
        type=canonical.type,
        name=canonical.name,
        aliases=merged_aliases,
        body=new_body,
        attributes=merged_attributes,
        relations=merged_relations,
        derived_from=merged_derived_from,
        provenance=merged_prov,
        created_at=canonical.created_at,
        updated_at=canonical.updated_at,
        # E19: absorption product is fully agent-managed even if
        # the canonical input was user-authored — the merge itself
        # came from durin's auto-absorb pipeline. Subsequent runs
        # may continue to manage the resulting page.
        author="agent_created",
        extra=merged_extra,
    )


def _split_ref(entity_ref: str) -> tuple[str, str]:
    if ":" not in entity_ref:
        raise AbsorptionError(f"bad entity_ref {entity_ref!r}: expected '<type>:<slug>'")
    type_, slug = entity_ref.split(":", 1)
    return type_, slug

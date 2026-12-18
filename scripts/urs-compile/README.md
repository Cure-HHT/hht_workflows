# URS Compile Pipeline

Build the URS PDF + DOCX regulated deliverables from a consumer repo
holding the sponsor-overlay content (`spec/URS-manifest/`) and an
optional sibling associate repo providing cross-referenced spec
content via the federated elspais graph.

## Layout

```text
scripts/urs-compile/
├── compile-urs.sh             # Local-dev / CI entry point
├── compile-urs.py             # Python orchestrator
├── urs_compile/               # Helper modules (graph_loader, ordering, manifest, render)
├── pandoc-filters/            # Lua filters (table-grid, table-autofit-docx, image-normalize, code-breakable, assertion-label-italic)
├── urs-template.latex         # Generic LaTeX template; sponsor identity comes from \sponsorName macros
├── urs-section-map.yaml       # Chapter/section ordering manifest
├── build_docx_reference.py    # Generates the pandoc docx style reference at build time
└── test_compile_urs/          # pytest suite
```

`urs-reference.docx` is not committed — it is generated each build
from `build_docx_reference.py` so the headers and footers carry the
sponsor identity of the active build.

## Sponsor identity

The consumer repo supplies `spec/URS-manifest/sponsor-info.yaml`:

```yaml
sponsor_name: "Acme Therapeutics, Inc."
protocol_number: "ACME-1234-C01"
protocol_version: "1.0"
```

`compile-urs.py` reads this file at build time and writes a small
LaTeX include-in-header file (`build/sponsor-header.tex`) that
`\renewcommand`'s the `\sponsorName`, `\protocolNumber`, and
`\protocolVersion` macros declared with `\providecommand` defaults in
`urs-template.latex`. The same file is reused for the term-index PDF
so the two deliverables stay in lockstep.

If `sponsor-info.yaml` is absent, the template's placeholder defaults
(`[SPONSOR_NAME]`, `[PROTOCOL]`, `1.0`) render in the output — a
deliberately visible failure mode.

## Consumer-supplied URS-manifest layout

`compile-urs.py` looks for each manifest-referenced prose file in
PRIMARY_ROOT first, then ASSOCIATE_ROOT as a fallback. This lets the
sponsor-overlay prose (cover, frontmatter, sponsor-info) live in the
sponsor repo while platform-generic prose (chapter intros, appendices)
stays in the platform repo.

Sponsor-overlay (PRIMARY_ROOT only):

```text
spec/URS-manifest/
├── sponsor-info.yaml          # Sponsor identity (above)
├── urs-cover.tex              # LaTeX cover snippet (uses \sponsorName etc.)
├── urs-term-index-cover.tex   # LaTeX cover snippet for the term-index PDF
├── cover.md                   # Markdown cover prepended to the DOCX output
├── frontmatter.md             # Markdown frontmatter prepended to both outputs
├── ch7-intro.md               # Sponsor Configuration Requirements chapter intro
└── appendices.md              # Appendix prose appended after the body
```

Platform-generic (typically ASSOCIATE_ROOT, but may live in either):

```text
spec/URS-manifest/
└── ch4-intro.md, ch5-intro.md, ch6-intro.md   # Chapter intros
```

## Section ordering and pagination

Within each manifest section, REQs keep their source order, except that
REQs sharing one kebab name after the namespace/level prefix
(`DIARY-PRD-user-account-deactivate` + `DIARY-GUI-user-account-deactivate`)
merge into a single level-3 section: one numbered heading (the PRD twin's
title), the GUI twin following heading-less in the same section — see
`urs_compile/ordering.py`. Only PRD and GUI levels appear in the
deliverable.

Chapters declare a `scope`: `core` chapters emit DIARY-* REQs only;
a `sponsor` chapter collects every sponsor-namespace REQ from the files
it references, so sponsor configuration REQs land in their own chapter
instead of interleaving with the platform REQs.

Table widths (docx): `table-autofit-docx.lua` sizes each auto-width
table's columns from content — the longest unbreakable word is the
floor (headers may wrap between words but never mid-word), prose
columns absorb the spare width, and the table spans the full text
width. Pandoc-derived all-equal widths (from uniform pipe-table
separators) are recomputed; authored unequal widths (grid tables) are
kept, and empty columns (signature blanks) stay wide. The PDF target
keeps its own `table-grid.lua` treatment.

Pagination: every body section (level-2 heading) starts on a fresh page;
every level-3 heading starts on a fresh page EXCEPT the first one of
each section, which shares the section's opening page. The assembler
emits a page-break marker before each section heading (`{=latex}` for
the PDF — which also raises the flag the template's `\subsection`
format consumes — and `{=openxml}` for the docx, folded into
`pageBreakBefore` by `_apply_heading_page_breaks`). Frontmatter,
appendix, and glossary headings are unaffected.

Glossary pruning: the federated glossary (`elspais glossary`) aggregates
every defined term across all repos — including core-glossary and
DEV/OPS-only vocabulary that never appears in this PRD/GUI deliverable.
With `prune_glossary: true` (the manifest default), `prune_glossary_terms`
drops every glossary entry and external-standard reference whose term is
not referenced anywhere in the assembled body (frontmatter + chapters +
appendices). Matching is acronym-aware (`CRA (Clinical Research
Associate)` is kept when the body cites `CRA`), word-bounded, and
plural/possessive-tolerant; pruning is NOT transitive over surviving
definitions (a term used only inside another kept entry's definition is
still dropped). Letter sub-headings left empty fall back to "No terms.";
the `# References` section is dropped entirely when no reference is cited.
Set `prune_glossary: false` to emit the full federated glossary.

## Local CLI usage

From the consumer repo's worktree:

```bash
/path/to/hht_workflows/scripts/urs-compile/compile-urs.sh \
    /path/to/consumer/worktree \
    /path/to/associate/worktree   # optional
```

Outputs land in `<primary-root>/docs/`. The basename derives from the manifest
filename (without `.yaml`): manifest `spec/URS-manifest/urs.yaml` (the default)
produces:

```text
docs/urs.pdf
docs/urs.docx
docs/urs-term-index.pdf
docs/urs-term-index.docx
docs/urs-build-provenance.md
```

Override the stem with `OUTPUT_BASENAME=custom` to produce `docs/custom.pdf`
etc., or set `MANIFEST=spec/URS-manifest/other.yaml` to use a different manifest
(stem `other` derives automatically).

### What the provenance record identifies

`docs/<stem>-build-provenance.md` names the revision of every out-of-repo input
the deliverables were compiled from — this pipeline, and each federated source.

Each identity is read from the source tree itself, by `source-identity.sh`:

| The tree is | Identified by |
| ----------- | ------------- |
| an artifact obtained at a pinned commit | `.upstream-repo` and `.upstream-commit`, written by `obtain-upstream` |
| a working tree | the origin remote, and `git describe` |
| neither | a row saying which of the two is missing, and where |

The pipeline's own row is read the same way, with one addition: where the
compile runs as a composite action, the action's repository and the reference
the caller pinned it at name it instead. A remotely-`uses:`d action is a
downloaded tarball with no `.git`, so git identifies it no better than it
identifies an obtained tree — and the reference is what the caller actually
chose, which a description of the working tree is not.

The stamp wins where both exist. A stamped tree that someone also ran `git init`
in holds the artifact's content whatever its working history says, and only the
stamp names what the compile actually read.

A history the pipeline fabricated is refused rather than described. A pipeline
image initialises a repository over the tree it holds, for tools that need
one, and authors that commit as `pipeline@invalid`; its revision names nothing
upstream. Such a tree must carry a stamp, or the compile stops.

Where `COMPILE_IMAGE` names the image the compile ran in, by digest, the record
names it too. A tag is refused: it can be moved to another image after the
deliverable is written.

The third row is deliberately not the word `unknown`. A row reading `unknown`
looks like a value, and a reader cannot tell from it whether the source was
unstamped, unversioned, or simply absent.

### Reproducible builds

`SOURCE_DATE_EPOCH` fixes the build date the provenance file records, and is
honoured by `pandoc` and `xelatex` as well, so it fixes the whole toolchain's
idea of now:

```bash
SOURCE_DATE_EPOCH=1788998400 ./compile-urs.sh /path/to/consumer/worktree
```

After rendering, the compile fixes the two things the epoch does not: the PDF
trailer identifier and the DOCX archive timestamps
(`../reproducible/normalise.py`, measured in
`docs/urs-reproducibility-findings.md`). So under one epoch, in one toolchain,
a recompile writes the same bytes for every deliverable. The `build-urs`
action sets the epoch to the commit time of `primary-root`'s HEAD unless
`source-date-epoch` is given.

Unset, the date comes from the clock. That means a recompile from identical
sources produces a different provenance file the next day, so two builds cannot
be compared byte for byte unless the epoch is fixed. Set it to a value derived
from the sources being compiled — the newest input commit's date — rather than
to an arbitrary constant, so the recorded date still means something.

Prerequisites:

- `pandoc` 3.x and `xelatex` on `PATH`
- `python3` 3.12+ with PyYAML, Jinja2 and python-docx at the versions the
  consumer repo's `.github/versions.env` declares
  (`DELIVERABLES_PYYAML_VERSION`, `DELIVERABLES_JINJA2_VERSION`,
  `DELIVERABLES_PYTHON_DOCX_VERSION`)
- `elspais` 0.117+ (the consumer repo's `.elspais.toml` plus a local
  `.elspais.local.toml` declaring the associate path)

## Composite action

In a consumer-repo workflow:

```yaml
- uses: actions/checkout@v7
- uses: actions/checkout@v7
  with:
    repository: Cure-HHT/hht_diary
    path: associate
    token: ${{ secrets.ASSOCIATE_REPO_TOKEN }}
- uses: Cure-HHT/hht_workflows/.github/actions/build-urs@<commit-sha>
  with:
    associate-root: associate
```

The tool versions are the caller's: the action reads `ELSPAIS_VERSION`,
`PYTHON_VERSION`, `PANDOC_VERSION`, `PANDOC_SHA256`,
`DELIVERABLES_PYYAML_VERSION`, `DELIVERABLES_JINJA2_VERSION` and
`DELIVERABLES_PYTHON_DOCX_VERSION` from the calling repository's
`.github/versions.env` at `$GITHUB_WORKSPACE`, so the caller checks its own
repository out at the workspace root. It installs exactly those releases of
elspais and the Python packages the compile imports, so a URS built in CI and
one built locally from the same pins use the same packages. A missing file or
key fails the build.

The action installs pandoc, xelatex, and elspais; runs `compile-urs.sh`;
and uploads the four URS deliverables as a `urs-deliverables` artifact.

## Tests

```bash
cd scripts/urs-compile
pip install "PyYAML==$DELIVERABLES_PYYAML_VERSION" \
  "Jinja2==$DELIVERABLES_JINJA2_VERSION" \
  "python-docx==$DELIVERABLES_PYTHON_DOCX_VERSION" lxml pytest
pytest test_compile_urs/
```

The versions are the ones this repository's `.github/versions.env` declares.

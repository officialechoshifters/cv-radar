"""Central configuration for CV Radar."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
INDEX_FILE = DATA_DIR / "index.json"
RESULTS_FILE = DATA_DIR / "last_results.json"
EXCEL_FILE = DATA_DIR / "last_results.xlsx"  # ranked list exported to Excel
BUILD_LOCK = DATA_DIR / "build.lock"  # written while an index build is running
CHECKPOINT_FILE = DATA_DIR / "build_checkpoint.json"  # resume point for interrupted builds

# A running build heartbeats this file every batch. Locks older than this are
# treated as stale (e.g. a crash) so a fresh build is not blocked forever.
BUILD_LOCK_STALE_S = 1800

DEFAULT_CV_FOLDER = PROJECT_ROOT / "CV for test"
DEFAULT_MODEL = "qwen3:8b"
# Fast semantic-search model used to pre-filter the whole pool before the slow
# LLM scoring pass. It never generates text, so it is ~100x faster than a chat
# model. Change to "nomic-embed-text" for an even faster (but English-focused)
# embedder if desired.
EMBED_MODEL = "bge-m3"

OLLAMA_HOST = "http://localhost:11434"

# ---- Pass 1a: fast identity pass (doc type / name / language / title only) ----
IDENTITY_MAX_DOC_CHARS = 800    # per-document text budget (name+language needs little)
IDENTITY_BATCH_CHARS = 8000     # ~10 docs/batch; keeps total tokens safely under NUM_CTX
IDENTITY_CONCURRENCY = 2        # parallel Ollama calls (kept low: 8GB GPU is shared)
# Identity output is tiny (~30 tokens/doc); a hung request should fail fast so
# the per-doc fallback can retry instead of stalling the whole pass for 15 min.
IDENTITY_TIMEOUT = (15, 300)
# Keep the chat model resident between batches (default 5-min idle eviction was
# reloading the 5.5GB model between batches, adding minutes of reload tax).
KEEP_ALIVE = "30m"

# ---- Pass 1b: embeddings (fast pre-filter, no LLM generation) ----
EMBED_DOC_CHARS = 30000         # per-doc text budget embedded (bge-m3 handles 8192 tokens ~ 30k chars; a 2500-char head window silently hid deep content and cut strong candidates like a CFO whose cover letter leads the CV)
EMBED_BATCH = 16                # docs per /api/embed call

# ---- Pre-filtering ----
PRE_FILTER_TOP_N = 60           # how many candidates the AI deep-scores per brief
# The prefilter is hybrid: cosine similarity to the brief PLUS a small boost per
# high-signal brief term found in the CV text. Pure embedding similarity alone
# can silently drop a strong candidate whose CV uses the brief's own vocabulary
# (real case: ranked #65 by similarity, #2 when deep-scored), so keyword
# coverage rescues exactly those borderline shortlist candidates.
PREFILTER_KEYWORD_WEIGHT = 0.003   # score added per matched keyword (capped)
PREFILTER_KEYWORD_MAX_HITS = 20    # boost cap: 0.003 * 20 = +0.06 max
PREFILTER_KEYWORD_MAX_TERMS = 40   # high-signal terms extracted from the query
PROFILE_TOP_N = 20              # how many of those get full structured profiles

# ---- Full profile extraction (shortlist only; also used by the demo script) ----
# The profile pass reads the WHOLE document. CVs in this pool run 1.4k-215k
# chars (median ~8k, p90 ~14k), and education, certifications, contact and the
# most recent roles often live in the last pages (or in different fonts /
# headers / footers). Truncating the text loses real information, so the only
# limit is the model's context: docs up to EXTRACT_MAX_DOC_CHARS are read in
# full; the rare multi-hundred-KB scan falls back to a head+tail window so it
# still fits in the context window.
EXTRACT_MAX_DOC_CHARS = 80000   # whole-document cap (covers ~all real CVs)
EXTRACT_HEAD_CHARS = 6000       # fallback window for over-cap scans:
EXTRACT_TAIL_CHARS = 2500       # head + education/contact-bearing tail
EXTRACT_BATCH_CHARS = 14000
EXTRACT_IMPLICIT_MAX = 5
# The richer schema (work history, structured education, certifications) plus
# full-document input needs the model's maximum context window (qwen3:8b =
# 32768 tokens). Profiles only run for the shortlist (top PROFILE_TOP_N), so
# the larger window is cheap.
EXTRACT_NUM_CTX = 32768
EXTRACT_MAX_OUTPUT_TOKENS = 8192
EXTRACT_TIMEOUT = (15, 600)
# Bump when the profile schema OR the reading window changes: cached profiles
# with an older version are re-extracted lazily on the next ranking instead of
# staying stale (v3 = whole-document reading).
EXTRACT_PROFILE_VERSION = 3
# Single-threaded while the profile pass uses a 32k context window: two
# concurrent 32k-context calls on the 8GB GPU (5.5GB model + ~2.4GB KV each)
# would not fit in VRAM.
PROFILE_CONCURRENCY = 1

# ---- Pass 2: scoring ----
# Scoring judges every criterion on the WHOLE document too (same cap as profile
# extraction): the /5 skill scores and the company /3 must be based on the full
# CV, not a truncated head. Docs over SCORE_MAX_DOC_CHARS fall back to a
# head+tail window via extract._window so a batch of two still fits the 32k
# context (median CV ~8k chars, p90 ~14k, so almost everything is read whole).
SCORE_MAX_DOC_CHARS = 30000
SCORE_BATCH = 2                 # candidates per LLM call (kept small; output per
                                # candidate is large now: score + comment + evidence)
SCORE_CONCURRENCY = 1           # 32k context per call: 2 concurrent risks GPU OOM
# Scoring output grew ~4x with per-criterion scores and comments, and input is
# now the full document, so scoring gets the model's max context (qwen3:8b =
# 32768). Profile extraction uses the same (EXTRACT_NUM_CTX); only the fast
# identity and criteria passes keep the 4k context.
SCORE_NUM_CTX = 32768
SCORE_MAX_OUTPUT_TOKENS = 8192
# Scoring output is sizable (verdict + evidence per criterion per candidate), so
# the read timeout is generous but not the 900s default: a wedged batch should
# fail and be retried per-candidate within minutes, not stall for a quarter hour.
SCORE_TIMEOUT = (15, 600)

# ---- Model ----
NUM_CTX = 4096                  # 8k was slower and unused; 4k fits every prompt here
# Hard cap on generated tokens per call. A read timeout alone cannot stop a
# runaway generation that keeps producing tokens (it only fires when the
# connection stalls), so this bounds output length for identity/criteria/extract.
# Scoring overrides it with SCORE_MAX_OUTPUT_TOKENS (its output is ~4x larger).
MAX_OUTPUT_TOKENS = 4096
TEMPERATURE = 0.0
REQUEST_TIMEOUT = (15, 900)

# ---- Deduplication ----
DUPLICATE_JACCARD = 0.80          # cross-name near-duplicate threshold
SAME_NAME_DUP_JACCARD = 0.45      # same-name, same-language version threshold
MAX_FINGERPRINT_TOKENS = 4000

# ---- UI ----
DEFAULT_DETAIL_TOP = 25           # how many top candidates get full detail cards

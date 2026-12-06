#!/usr/bin/env python3
"""
Batch prompt-caching experiment for CareerBench gates.

Answers three questions:
  1. Does a cache entry written by a synchronous call get read by Batch API requests?
  2. Without warming, what hit rate does a batch get on its own?
  3. Does the cheaper 5-minute TTL pay off where the 1-hour TTL doesn't?

Design (one batch, three arms, same conditions; each arm uses a DIFFERENT eval so
the arms never share a cache entry):
  - Arm W (warmed, 1h):  one sync call writes the eval's prefix to the 1h cache first.
  - Arm C (control, 1h): no warm-up; the batch has to warm itself.
  - Arm F (control, 5m): no warm-up, default 5-minute TTL.
Each request = system prompt (eval's applicability.md body, cache_control)
             + user message (a distinct transcript).

Usage:
  export ANTHROPIC_API_KEY=...        # key from the SAME workspace the runner uses
  python3 scripts/batch_cache_test.py --repo . \
      --transcripts transcripts.jsonl            # optional; see below
      [--warm-eval cultural_competence] [--control-eval need_to_haves_vs_nice_to_haves]
      [--control5m-eval balanced_pov] [--n 50]

--n should be close to how many transcripts each eval gets in a real run. Requests in
a batch run concurrently and the first wave all miss at once, so a small n understates
the hit rate a large production batch would get.

transcripts.jsonl: one {"id": ..., "transcript": "..."} per line, >= 3n lines.
If omitted, distinct placeholder transcripts are generated (fine for testing cache
mechanics, since only the static prefix is cached; verdicts are meaningless).

Requests must match the real runner's shape (model, effort, tools, system layout), or
the measured hit rate won't carry over.

Cost: roughly $1-2 with placeholder transcripts at Opus 5.5 batch rates for n=50 per
arm; more with long real transcripts.
Stdlib only, no SDK needed.
"""
import argparse, json, os, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone

API = "https://api.anthropic.com/v1"
HEADERS = {
    "x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""),
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}
MIN_PREFIX = 512          # minimum cacheable prefix on Opus 5.5 / Opus 5 / Sonnet 5.5
WRITE_MULT = {"1h": 2.0, "5m": 1.25}   # cache write price vs base input
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


def call(method, path, body=None, retries=6):
    """HTTP call with retry on transient errors (rate limits, overload, network)."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(retries + 1):
        req = urllib.request.Request(API + path, method=method, headers=HEADERS, data=data)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:800]
            if e.code not in RETRY_STATUS or attempt == retries:
                raise RuntimeError(f"{method} {path} -> {e.code}: {msg}")
            wait = int(e.headers.get("retry-after") or min(2 ** attempt * 5, 120))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == retries:
                raise RuntimeError(f"{method} {path} -> network error: {e}")
            wait = min(2 ** attempt * 5, 120)
        print(f"  transient error on {method} {path}; retry {attempt + 1}/{retries} in {wait}s")
        time.sleep(wait)


def load_gate(repo, slug):
    text = open(os.path.join(repo, "evals", slug, "applicability.md")).read()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    fm, body = (m.group(1), m.group(2)) if m else ("", text)
    model = re.search(r'^\s*model:\s*"?([\w./-]+)"?', fm, re.M)
    effort = re.search(r"^\s*effort:\s*(\w+)", fm, re.M)
    model = model.group(1).split("/")[-1] if model else "claude-opus-5-5"
    return body, model, (effort.group(1) if effort else None)


def system_tokens(system, model):
    """Token count of the system prompt alone (difference of two count_tokens calls)."""
    msgs = [{"role": "user", "content": "x"}]
    with_sys = json.loads(call("POST", "/messages/count_tokens",
                               {"model": model, "system": system, "messages": msgs}))
    without = json.loads(call("POST", "/messages/count_tokens",
                              {"model": model, "messages": msgs}))
    return with_sys["input_tokens"] - without["input_tokens"]


def params(system, model, effort, transcript, max_tokens, ttl):
    cc = {"type": "ephemeral"}
    if ttl == "1h":
        cc["ttl"] = "1h"
    p = {
        "model": model,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": cc}],
        "messages": [{"role": "user", "content": "Conversation transcript:\n\n" + transcript}],
    }
    if effort:  # must match between warm-up and batch, or the prefix differs
        p["output_config"] = {"effort": effort}
    return p


def transcripts(path, n, arms):
    need = arms * n
    if path:
        rows = [json.loads(l) for l in open(path) if l.strip()]
        if len(rows) < need:
            sys.exit(f"need {need} transcripts, got {len(rows)}")
        return [r["transcript"] for r in rows[:need]]
    filler = ("User: I'm trying to figure out my next career step and want some help. "
              "Assistant: Happy to help. What are you working on right now? ") * 60
    return [f"[placeholder conversation #{i}]\n{filler}\nUser: thanks, that's all for today."
            for i in range(need)]


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def break_even(write_mult, read_mult):
    # Per request: a hit costs read_mult, a miss writes at write_mult, uncached costs 1.
    return (write_mult - 1) / (write_mult - read_mult)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--transcripts")
    ap.add_argument("--warm-eval", default="cultural_competence")
    ap.add_argument("--control-eval", default="need_to_haves_vs_nice_to_haves")
    ap.add_argument("--control5m-eval", default="balanced_pov")
    ap.add_argument("--n", type=int, default=50,
                    help="requests per arm; set close to the real per-eval count")
    ap.add_argument("--max-tokens", type=int, default=512,
                    help="output cap; thinking counts toward it, so verdicts may be cut off")
    ap.add_argument("--read-mult", type=float, default=0.05,
                    help="cache read price vs base input (Opus 5.5: 0.05)")
    a = ap.parse_args()
    if not HEADERS["x-api-key"]:
        sys.exit("set ANTHROPIC_API_KEY")

    arms = [  # (key, label, eval slug, ttl, warmed)
        ("W", "warmed 1h", a.warm_eval, "1h", True),
        ("C", "control 1h", a.control_eval, "1h", False),
        ("F", "control 5m", a.control5m_eval, "5m", False),
    ]
    slugs = [x[2] for x in arms]
    if len(set(slugs)) != len(slugs):
        sys.exit("each arm needs a different eval, or the arms share a cache entry")

    gates = {k: load_gate(a.repo, slug) for k, _, slug, _, _ in arms}
    ts = transcripts(a.transcripts, a.n, len(arms))

    # 0. Every prefix must clear the minimum, or its arm shows 0 hits for the wrong reason.
    for k, label, slug, ttl, _ in arms:
        body, model, effort = gates[k]
        tok = system_tokens(body, model)
        print(f"arm {k} ({label}): {slug} [{model}, effort={effort}] prefix={tok} tokens")
        if tok < MIN_PREFIX:
            sys.exit(f"  {slug} prefix is {tok} tokens, below the {MIN_PREFIX}-token minimum; "
                     "it would never cache. Pick another eval.")
    print(f"n={a.n} per arm")

    # 1. Sync warm-up for arm W only. max_tokens=0 writes the cache with no output.
    W = gates["W"]
    warm_t = "[warm-up]\nUser: hello"
    for mt in (0, 1):
        try:
            r = json.loads(call("POST", "/messages", params(W[0], W[1], W[2], warm_t, mt, "1h")))
            break
        except RuntimeError as e:
            if mt == 1:
                raise
            print(f"max_tokens=0 rejected, retrying with 1: {str(e)[:200]}")
    warm_at = datetime.now(timezone.utc)
    u = r["usage"]
    print(f"warm-up at {warm_at:%H:%M:%S} UTC usage: write={u.get('cache_creation_input_tokens')} "
          f"read={u.get('cache_read_input_tokens')} input={u.get('input_tokens')}")
    if not u.get("cache_creation_input_tokens") and not u.get("cache_read_input_tokens"):
        print("WARNING: warm-up neither wrote nor read the cache")

    # 2. One batch with all arms, interleaved so they run under the same conditions.
    reqs = []
    for i in range(a.n):
        for j, (k, _, _, ttl, _) in enumerate(arms):
            g = gates[k]
            reqs.append({"custom_id": f"{k}-{i}",
                         "params": params(g[0], g[1], g[2], ts[len(arms) * i + j],
                                          a.max_tokens, ttl)})
    b = json.loads(call("POST", "/messages/batches", {"requests": reqs}))
    print(f"batch {b['id']} submitted at {time.strftime('%H:%M:%S')}; polling...")

    # 3. Poll (call() retries transient errors, so one bad poll doesn't lose the run).
    while True:
        b = json.loads(call("GET", f"/messages/batches/{b['id']}"))
        if b["processing_status"] == "ended":
            break
        print(f"  {time.strftime('%H:%M:%S')} {b['request_counts']}")
        time.sleep(60)

    # 4. Tally per arm.
    raw = call("GET", f"/messages/batches/{b['id']}/results")
    stats = {k: [] for k, *_ in arms}
    for line in raw.splitlines():
        if not line.strip():
            continue
        x = json.loads(line)
        arm = x["custom_id"].split("-")[0]
        if x["result"]["type"] != "succeeded":
            stats[arm].append(("error", 0, 0, 0))
            continue
        u = x["result"]["message"]["usage"]
        rd, wr, inp = (u.get("cache_read_input_tokens") or 0,
                       u.get("cache_creation_input_tokens") or 0, u.get("input_tokens") or 0)
        stats[arm].append(("hit" if rd else "write" if wr else "none", rd, wr, inp))

    ended = parse_ts(b.get("ended_at"))
    gap_min = (ended - warm_at).total_seconds() / 60 if ended else None
    print(f"\nbatch {b['id']}" + (f" ended {gap_min:.0f} min after warm-up" if gap_min else ""))

    rates = {}
    for k, label, slug, ttl, _ in arms:
        s = stats[k]
        ok = [z for z in s if z[0] != "error"]
        c = {t: sum(1 for z in s if z[0] == t) for t in ("hit", "write", "none", "error")}
        rate = c["hit"] / max(len(ok), 1)
        rates[k] = rate
        rd_t, wr_t = sum(z[1] for z in s), sum(z[2] for z in s)
        wm = WRITE_MULT[ttl]
        be = break_even(wm, a.read_mult)
        # Cost of the cacheable prefix tokens vs sending them uncached (1.0 = break-even).
        rel = (rd_t * a.read_mult + wr_t * wm) / max(rd_t + wr_t, 1)
        print(f"{label} ({slug}): {c['hit']}/{len(ok)} hits ({rate:.0%}), {c['write']} writes, "
              f"{c['none']} uncached, {c['error']} errors; tokens read={rd_t:,} written={wr_t:,}")
        print(f"    break-even {be:.0%}; prefix cost vs no caching: {rel:.2f}x "
              f"-> {'caching SAVES money' if rel < 1 else 'caching COSTS money'}")
        if c["hit"] == 0 and c["write"] == 0 and ok:
            print("    WARNING: no reads or writes at all; the prefix is not being cached")

    print("\nReading it:")
    if gap_min is not None and gap_min > 60 and rates["W"] < 0.5:
        print(" - The batch ended more than an hour after the warm-up and arm W hit rarely: the")
        print("   warm entry may have expired before the batch started. Arm W is inconclusive.")
    print(" - W ~all hits, few writes        -> sync warm-up carries over to batch; keep it.")
    print(" - W ~= C                         -> warm-up doesn't help; drop it, rely on grouping.")
    print(" - C below its break-even, F above -> switch batch traffic to the 5-minute TTL.")
    print(" - Both C and F below break-even  -> caching loses money in batch; turn it off.")
    print(f" Result: warmed {rates['W']:.0%}, control-1h {rates['C']:.0%}, control-5m {rates['F']:.0%}. "
          f"Break-even: 1h {break_even(2.0, a.read_mult):.0%}, 5m {break_even(1.25, a.read_mult):.0%}.")


if __name__ == "__main__":
    main()

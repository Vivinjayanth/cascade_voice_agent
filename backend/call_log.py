"""The key, the prices, and the log of a call. Both ways of running a call (server.py, agent.py) use this."""
import csv
import json
import os
import statistics
import time
from datetime import datetime
from pathlib import Path

import form

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # the key (.env) and the logs (calls) stay outside the code
PAGE = ROOT / "frontend" / "index.html"
CALLS = ROOT / "calls"
#: Rupees, pay as you go, without GST (docs.sarvam.ai pricing page, 22 Dec 2026).
PRICE = {
    "llm_in": 10 / 1e6, "llm_cached": 0.25 / 1e6, "llm_out": 25 / 1e6, "stt_minute": 0.49,
    "bulbul:v4-flash": 2 / 1000, "bulbul:v3": 3 / 1000,
}


def api_key() -> str:
    """Read at every call, so a key added to .env works without a restart."""
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "SARVAM_API_KEY" and value.strip():
                return value.strip().strip("\"'")
    return os.getenv("SARVAM_API_KEY", "").strip()


class Log:
    """Everything about one call: log.jsonl as it happens; summary.json, report.json and a line in calls.csv at the end."""

    def __init__(self):
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")[:-3]
        self.dir = CALLS / stamp
        self.dir.mkdir(parents=True)
        self.file = open(self.dir / "log.jsonl", "a", encoding="utf-8")
        self.start = time.monotonic()
        self.turns: list[dict] = []
        self.n = {"llm": 0, "llm_repeats": 0, "llm_cancelled": 0, "tts": 0, "stt_connections": 0, "errors": 0, "interruptions": 0}
        self.use = {"prompt": 0, "cached": 0, "output": 0, "stt_seconds": 0.0, "bulbul:v4-flash": 0, "bulbul:v3": 0}
        self.estimated = False
        self.price = PRICE  # server.py puts another model's prices here

    def add(self, event: str, **data) -> None:
        if not self.file.closed:
            line = json.dumps({"at": round(time.monotonic() - self.start, 3), "event": event, **data}, ensure_ascii=False)
            key = api_key()  # an error's text can hold the request's headers
            self.file.write((line.replace(key, "(key)") if len(key) > 8 else line) + "\n")
            self.file.flush()

    def llm(self, turn: int, messages: list[dict], out: str, tokens, began: float, first: float | None) -> None:
        """One request to the model. ``tokens``: (prompt, of them cached, output), or None when it was stopped half way."""
        exact = bool(tokens)
        if not exact:  # about four letters a token (fewer in Indian scripts)
            self.n["llm_cancelled"] += 1
            self.estimated = True
            tokens = (sum(len(m["content"]) for m in messages) // 4, 0, len(out) // 3)
        for k, v in zip(("prompt", "cached", "output"), tokens):
            self.use[k] += v
        self.add(
            "llm", turn=turn, messages=messages, output=out, prompt_tokens=tokens[0], cached_tokens=tokens[1], output_tokens=tokens[2],
            estimated=not exact, first_token_ms=round((first - began) * 1000) if first else None, total_ms=round((time.monotonic() - began) * 1000),
        )

    def turn(self, turn: dict, spoken: str, asks: str, record: bool) -> dict | None:
        """One reply, with how long each step of it took."""
        if "t_final" not in turn:
            return None
        ms = lambda a, b: round((turn[b] - turn[a]) * 1000) if a in turn and b in turn else None  # noqa: E731
        row = {
            "turn": turn["turn"], "asked": turn["asked"], "said": turn["said"], "next": asks, "spoken": spoken, "language": turn["language"],
            # From the moment they stopped talking: the pause that ends a turn is counted too.
            "reply_delay": ms("t_end", "t_audio") + turn["pause"] if record and turn["said"] and ms("t_end", "t_audio") is not None else None,
            "stt": ms("t_end", "t_final") if record else None, "llm_first_token": ms("t_final", "t_token"),
            "check": ms("t_final", "t_checked"), "tts_first_audio": ms("t_text", "t_audio"), "repeated": turn.get("repeated"),
        }
        self.turns.append(row)
        self.add("turn", **row, cost=self.cost())
        return row

    def cost(self) -> dict:
        u = self.use
        parts = {
            "speech_to_text": u["stt_seconds"] / 60 * PRICE["stt_minute"],
            "llm": (u["prompt"] - u["cached"]) * self.price["llm_in"] + u["cached"] * self.price["llm_cached"] + u["output"] * self.price["llm_out"],
            "text_to_speech": sum(u[m] * PRICE[m] for m in ("bulbul:v4-flash", "bulbul:v3")),
        }
        if u.get("prism_tokens"):  # the decision model, when it is on: Rs 4 a million tokens (prism.py)
            parts["decisions"] = u["prism_tokens"] * 4 / 1e6
        total, mins = sum(parts.values()), max(time.monotonic() - self.start, 1) / 60
        return {**{k: round(v, 3) for k, v in parts.items()}, "total": round(total, 3), "per_minute": round(total / mins, 3)}

    def summary(self) -> dict:
        def stats(key):
            v = sorted(t[key] for t in self.turns if t.get(key) is not None)
            return {"median": round(statistics.median(v)), "p90": round(v[min(len(v) - 1, int(len(v) * 0.9))]), "max": round(v[-1])} if v else None

        return {
            "seconds": round(time.monotonic() - self.start, 1), "turns": len(self.turns), "api_calls": self.n,
            "api_calls_total": self.n["llm"] + self.n["tts"] + self.n["stt_connections"],
            "usage": {**self.use, "stt_seconds": round(self.use["stt_seconds"], 1)},
            "cost_rupees": self.cost(), "cost_note": "Approximate: list prices without GST." + (" Some token counts are estimates." if self.estimated else ""),
            "latency_ms": {k: stats(k) for k in ("reply_delay", "stt", "llm_first_token", "check", "tts_first_audio")},
        }

    def close(self, state: form.State, reason: str, languages: list[str]) -> tuple[dict, dict]:
        summary, report = {**self.summary(), "ended": reason, "languages": languages}, state.report()
        self.add("call.end", **summary)
        self.file.close()
        for name, data in (("summary", summary), ("report", report)):
            (self.dir / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        book = CALLS / "calls.csv"
        row = {
            "call": self.dir.name, "seconds": summary["seconds"], "turns": summary["turns"], "api_calls": summary["api_calls_total"],
            "llm_calls": self.n["llm"], "llm_repeats": self.n["llm_repeats"], "errors": self.n["errors"], "cost_rupees": summary["cost_rupees"]["total"],
            "rupees_per_minute": summary["cost_rupees"]["per_minute"], "median_delay_ms": (summary["latency_ms"]["reply_delay"] or {}).get("median"),
            "max_delay_ms": (summary["latency_ms"]["reply_delay"] or {}).get("max"), "complete": report["complete"],
            "languages": " ".join(languages), "ended": reason,
        }
        new = not book.exists()
        with open(book, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
            w = csv.DictWriter(f, row)
            if new:
                w.writeheader()
            w.writerow(row)
        with open(book, encoding="utf-8-sig") as f:
            summary["call_number"] = sum(1 for _ in f) - 1
        return summary, report

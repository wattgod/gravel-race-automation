"""Web research through the Monid CLI: web search and the text of web pages.

Every paid call in the research pipeline goes through `Budget.run`, so spend is
capped and counted in one place. The CLI holds the API key
(`monid keys add -k <key> -l main`); this module never sees it.

    npm install -g @monid-ai/cli@0.2.0

Set MONID_BIN to point at another binary (the tests use a fake one).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from pathlib import Path

CLI_VERSION = "0.2.0"
INSTALL = f"npm install -g @monid-ai/cli@{CLI_VERSION}"


class MonidError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def call(*args: str, timeout: int = 200) -> dict:
    """Run one `monid ... -j` command and return its JSON; raise MonidError on any failure."""
    env = {**os.environ, "NO_COLOR": "1"}
    try:
        proc = subprocess.run([os.environ.get("MONID_BIN", "monid"), *args, "-j"],
                              capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError:
        raise MonidError("NOT_INSTALLED", f"the monid CLI isn't installed: {INSTALL}") from None
    except subprocess.TimeoutExpired:
        raise MonidError("TIMEOUT", f"monid {args[0]} took over {timeout}s") from None
    try:
        data = json.loads(proc.stdout or "null")
    except json.JSONDecodeError:
        raise MonidError("BAD_OUTPUT", (proc.stdout or proc.stderr).strip()[:300]) from None
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        err = data["error"]
        raise MonidError(str(err.get("code") or "ERROR"), str(err.get("message") or err))
    if data is None:
        raise MonidError("NO_OUTPUT", proc.stderr.strip()[:300] or f"exit {proc.returncode}")
    return data


def fill(template, **values):
    """Copy a JSON body template, replacing "{name}" strings with values."""
    if isinstance(template, dict):
        return {k: fill(v, **values) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, **values) for v in template]
    if isinstance(template, str):
        whole = re.fullmatch(r"\{(\w+)\}", template)
        if whole:  # a whole-string placeholder keeps the value's type
            return values.get(whole.group(1), template)
        return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), template)
    return template


def all_text(obj) -> str:
    """Every string in a run's output, joined: what a page fetch returned, whatever its shape."""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return "\n".join(all_text(v) for v in obj.values())
    if isinstance(obj, list):
        return "\n".join(all_text(v) for v in obj)
    return ""


def http_status(obj) -> int:
    """The source's own HTTP status when the output reports one (a 404 page still costs a run)."""
    if isinstance(obj, dict):
        for key in ("statusCode", "status_code", "httpStatus"):
            if isinstance(obj.get(key), int):
                return obj[key]
        values = obj.values()
    elif isinstance(obj, list):
        values = obj
    else:
        return 0
    return next((code for code in map(http_status, values) if code), 0)


def result_rows(obj) -> list[dict]:
    """Search hits in a run's output: every object carrying a URL and a title."""
    rows = []
    if isinstance(obj, list):
        for v in obj:
            rows += result_rows(v)
    elif isinstance(obj, dict):
        url = obj.get("url") or obj.get("link")
        title = obj.get("title") or obj.get("name")
        if isinstance(url, str) and url.startswith("http") and isinstance(title, str):
            rows.append({"url": url, "title": title.strip(),
                         "snippet": str(obj.get("snippet") or obj.get("description") or obj.get("content") or "")[:400],
                         "date": str(obj.get("published_at") or obj.get("published_date") or obj.get("publishedDate")
                                     or obj.get("date") or obj.get("age") or "")})
        else:
            for v in obj.values():
                rows += result_rows(v)
    return rows


def records(obj) -> list[dict]:
    """Every object in a run's output that carries an http URL and a title or text:
    search hits, posts and videos alike. Returned as Monid gave them."""
    found = []
    if isinstance(obj, list):
        for v in obj:
            found += records(v)
    elif isinstance(obj, dict):
        url = obj.get("url") or obj.get("link")
        if isinstance(url, str) and url.startswith("http") and (obj.get("title") or obj.get("text")):
            found.append(obj)
        else:
            for v in obj.values():
                found += records(v)
    return found


def load_endpoints(path: Path) -> dict:
    cfg = json.loads(path.read_text())
    for name in ("search", "page"):
        ep = cfg.get(name) or {}
        if not ep.get("provider") or ep.get("price_usd") is None:
            raise MonidError("NOT_CONFIGURED", f"no Monid {name} endpoint set in {path}")
    return cfg


def charged_usd(run: object, listed: float) -> float:
    """What a finished run cost: Monid's reported charge (micro-dollars) when present, else the listed price."""
    if not isinstance(run, dict):
        return listed
    cost = run.get("cost")
    if isinstance(cost, dict) and "value" in cost:
        return float(cost["value"])
    reported = (run.get("billing") or {}).get("reportedCost") or {}
    if "value" in reported:
        value = float(reported["value"])
        return value / 1_000_000 if reported.get("unit") == "MICRO_DOLLAR" else value
    return listed


class Budget:
    """A spend cap for one command. Each run reserves its listed price first and
    settles to what Monid charged, so parallel runs can't overshoot the cap."""

    def __init__(self, max_usd: float):
        self.max_usd = max_usd
        self.spent = 0.0
        self.runs: list[dict] = []
        self._lock = threading.Lock()

    def estimate(self, endpoint: dict, calls: int) -> float:
        return round(float(endpoint["price_usd"]) * calls, 4)

    def request(self, endpoint: dict, values: dict, wait: int = 120) -> object:
        """Run an endpoint whose "body" and/or "query" templates are filled from values."""
        body = fill(endpoint["body"], **values) if "body" in endpoint else None
        query = fill(endpoint["query"], **values) if "query" in endpoint else None
        return self.run(endpoint, body, wait, query=query)

    def run(self, endpoint: dict, body: dict | None, wait: int = 120, query: dict | None = None) -> object:
        price = float(endpoint["price_usd"])
        with self._lock:
            if self.spent + price > self.max_usd + 1e-9:
                raise MonidError("OVER_BUDGET", f"next run would pass the ${self.max_usd:.2f} cap "
                                                f"(${self.spent:.2f} spent)")
            self.spent += price
        try:
            args = ["run", "-p", endpoint["provider"], "-e", endpoint["endpoint"]]
            if body is not None:
                args += ["-i", json.dumps(body)]
            if query is not None:
                args += ["--query", json.dumps(query)]
            data = call(*args, "-w", str(wait), timeout=wait + 30)
        except MonidError:
            with self._lock:  # nothing ran, or it failed before a charge we can see
                self.spent -= price
            raise
        charged = charged_usd(data, price)
        status = str(data.get("status") or "COMPLETED") if isinstance(data, dict) else "COMPLETED"
        with self._lock:
            self.spent += charged - price
            self.runs.append({"run": (data.get("runId") or data.get("id")) if isinstance(data, dict) else None,
                              "status": status, "cost": charged})
        if status != "COMPLETED":
            reason = data.get("reason") or data.get("error") or status
            raise MonidError(status, str(reason)[:300])
        return data.get("output", data) if isinstance(data, dict) else data

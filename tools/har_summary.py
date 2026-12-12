"""Summarise a browser HAR recording into the requests that matter, with secrets removed.

    python tools/har_summary.py recording.har > summary.json

Keeps method, URL, status, content type, query/form field NAMES (values only for fields
that don't look secret) and a trimmed JSON/CSV body. Drops all headers and cookies.
"""

import base64
import json
import re
import sys

SECRET = re.compile(r"(pass(word)?|pwd|token|secret|session|cookie|auth|csrf|key|email|user)", re.I)
INTERESTING = re.compile(r"(json|csv|fit|octet-stream|text/plain)", re.I)


def clean_fields(items):
    return {i["name"]: ("<redacted>" if SECRET.search(i["name"]) else i.get("value", "")[:100]) for i in items or []}


def trim(obj, depth=0):
    if isinstance(obj, dict):
        return {k: ("<redacted>" if SECRET.search(k) else trim(v, depth + 1)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [trim(v, depth + 1) for v in obj[:5]] + ([f"... {len(obj) - 5} more"] if len(obj) > 5 else [])
    return obj


def body_of(content):
    text = content.get("text") or ""
    if content.get("encoding") == "base64":
        try:
            text = base64.b64decode(text).decode("utf-8", "replace")
        except Exception:
            return "<binary>"
    mime = content.get("mimeType", "")
    if "json" in mime:
        try:
            return trim(json.loads(text))
        except Exception:
            pass
    if "csv" in mime or text.startswith("Start,End"):
        return text.splitlines()[:8]
    if "fit" in mime or "octet" in mime:
        return f"<binary {content.get('size', '?')} bytes>"
    return text[:300]


def main(path):
    with open(path, encoding="utf-8") as f:
        har = json.load(f)
    out = []
    for e in har["log"]["entries"]:
        req, res = e["request"], e["response"]
        mime = res.get("content", {}).get("mimeType", "")
        disp = next((h["value"] for h in res.get("headers", []) if h["name"].lower() == "content-disposition"), "")
        is_doc = mime.startswith("text/html") and req["method"] == "GET"
        if not (INTERESTING.search(mime) or disp or is_doc or req["method"] == "POST"):
            continue
        url = re.sub(r"([?&][^=]*(token|session|key|auth)[^=]*=)[^&]+", r"\1<redacted>", req["url"], flags=re.I)
        item = {"method": req["method"], "url": url, "status": res["status"], "mime": mime}
        if disp:
            item["content_disposition"] = disp
        if req.get("postData"):
            pd = req["postData"]
            item["form"] = (
                clean_fields(pd.get("params"))
                if pd.get("params")
                else ("<redacted>" if SECRET.search(pd.get("text", "")) else pd.get("text", "")[:300])
            )
        if not is_doc:
            item["body"] = body_of(res.get("content", {}))
        out.append(item)
    json.dump(out, sys.stdout, indent=2)


if __name__ == "__main__":
    main(sys.argv[1])

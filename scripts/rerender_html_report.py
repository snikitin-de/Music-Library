"""
Re-render an existing standalone HTML report from its embedded JSON payload.

This is useful for UI-only report changes because it avoids re-scanning a
network music library.
"""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--html", required=True, help="Existing standalone HTML report")
    parser.add_argument("--identity-report", default="reports/audio_identity.json")
    parser.add_argument("--state-dir", help="Persistent JSON state directory (defaults to the HTML folder)")
    args = parser.parse_args()

    html_path = Path(args.html).expanduser().resolve()
    state_dir = Path(args.state_dir).expanduser().resolve() if args.state_dir else html_path.parent
    text = html_path.read_text(encoding="utf-8")
    match = re.search(
        r'<script id="payload" type="application/json">(.*?)</script>',
        text,
        re.S,
    )
    if not match:
        raise SystemExit(f"Embedded payload was not found: {html_path}")

    payload = json.loads(html.unescape(match.group(1)))
    from identity_review import apply_review
    apply_review(payload,state_dir/'identity_review.json')
    identity_path = Path(args.identity_report).expanduser().resolve()
    if identity_path.exists():
        identity_files = json.loads(identity_path.read_text(encoding="utf-8-sig")).get("files", {})
        tracks = payload.get("library", {}).get("tracks", [])
        for track in tracks:
            identity = identity_files.get(str(track.get("path", "")), {})
            track["identity"] = identity
            track["identity_mismatch"] = bool(identity.get("mismatch"))
        payload["library"]["identity_mismatches"] = sum(
            bool(track.get("identity_mismatch")) for track in tracks
        )
    from identity_findings import apply_findings
    apply_findings(payload,state_dir/'identity_findings.json')
    generator_path = Path(__file__).with_name("generate_html_report.py")
    namespace: dict[str, object] = {}
    exec(compile(generator_path.read_text(encoding="utf-8"), str(generator_path), "exec"), namespace)
    render_html = namespace["render_html"]
    html_path.write_text(render_html(payload), encoding="utf-8")
    print(f"HTML report re-rendered: {html_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

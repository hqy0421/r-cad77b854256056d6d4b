"""Standard-library local HTTP service."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import urlsplit

from .catalog import Store
from .desk import Desk, DeskError
from .geometry import DrawingError
from .measure.routes import matches, run_route
from .measure.sources import MeasurementError
from .measure.worksheet import Worksheets


STATIC = Path(__file__).with_name("static")
PAGES = {"/": "index.html", "/desk.js": "desk.js", "/desk.css": "desk.css"}
for name in ["index.html", "measure.css", "desk.js", "ui.js", "pictures.js", "archive.js", "envelope.js", "overlay.js", "caliper.js", "draw.js"]:
    PAGES["/measurement/" + name] = "measurement/" + name
CASE_PATH = re.compile(r"/api/cases/([0-9a-f]{32})(?:/([A-Za-z0-9_-]+))?")
VEIN_INDEX_PATH = re.compile(r"/api/cases/([0-9a-f]{32})/veins/(\d+)(?:/([A-Za-z0-9_-]+))?")
REVISE_ACTIONS = {
    "revise", "revision", "amend", "amendment", "edit", "edit-vein",
    "edit-stroke", "vein-edit", "vein-revision", "revise-vein",
    "revise-stroke", "correct-vein", "correction", "fix-vein",
    "adjust-vein", "modify-vein", "change-vein", "vein", "stroke",
}
REVISION_LIST_ACTIONS = {"revisions", "vein-revisions", "amendments", "edits", "corrections"}
VEIN_LIST_ACTIONS = {"veins", "vein", "strokes"}


def handler_for(desk):
    book = Worksheets(desk.store)

    class Handler(BaseHTTPRequestHandler):
        def payload(self, data, kind, status=200, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def json_response(self, result, status=200):
            self.payload(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                         "application/json; charset=utf-8", status)

        def read_object(self):
            if self.headers.get_content_type() != "application/json":
                raise DeskError("请求须使用 JSON。", 415)
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise DeskError("无法读取请求长度。") from exc
            if not 1 <= size <= 256 * 1024:
                raise DeskError("请求为空或超过 256 KiB。", 413)
            try:
                body = json.loads(self.rfile.read(size).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
                raise DeskError("无法读取 JSON。") from exc
            if not isinstance(body, dict):
                raise DeskError("请求须为 JSON 对象。")
            return body

        def respond_revision(self, case_id, body):
            result = desk.revise_vein(case_id, body)
            # The canonical response is the new case itself; also nest it as
            # ``case`` for callers that expect an envelope.  ``result`` does
            # not point back at the envelope, so this cannot cycle.
            self.json_response({**result, "case": result}, HTTPStatus.CREATED)

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path in PAGES:
                file = STATIC / PAGES[path]
                self.payload(file.read_bytes(), mimetypes.guess_type(file.name)[0] + "; charset=utf-8")
                return
            self.dispatch(url, "GET")

        def do_POST(self):
            self.dispatch(urlsplit(self.path), "POST")

        def dispatch(self, url, method):
            path = url.path
            try:
                if matches(path):
                    run_route(self, url, method, book)
                    return
                if path == "/api/bootstrap" and method == "GET":
                    self.json_response(desk.bootstrap())
                    return
                if path == "/api/cases" and method == "POST":
                    body = self.read_object()
                    self.json_response(desk.submit(body.get("sketch"), body.get("title")), HTTPStatus.CREATED)
                    return
                if path == "/api/revisions" and method == "POST":
                    body = self.read_object()
                    source_id = (body.get("case_id") or body.get("source_id")
                                 or body.get("source_case_id") or body.get("origin_id"))
                    self.respond_revision(source_id, body)
                    return
                vein_match = VEIN_INDEX_PATH.fullmatch(path)
                if vein_match and method == "POST":
                    case_id, index, _action = vein_match.groups()
                    body = self.read_object()
                    body.setdefault("vein_index", int(index))
                    self.respond_revision(case_id, body)
                    return
                match = CASE_PATH.fullmatch(path)
                if match:
                    case_id, action = match.groups()
                    if method == "GET" and action is None:
                        self.json_response(desk.load(case_id))
                        return
                    if method == "GET" and action in REVISION_LIST_ACTIONS:
                        record = desk.load(case_id)
                        self.json_response({
                            "case_id": case_id,
                            "revisions": record["revisions"],
                            "vein_revisions": record["revisions"],
                            "amendments": record["revisions"],
                        })
                        return
                    if method == "GET" and action in VEIN_LIST_ACTIONS:
                        record = desk.load(case_id)
                        veins = record["sketch"]["veins"]
                        self.json_response({
                            "case_id": case_id,
                            "veins": [dict(vein, index=index) for index, vein in enumerate(veins)],
                        })
                        return
                    if method == "POST" and action:
                        body = self.read_object()
                        if action == "rerun":
                            self.json_response(desk.rerun(case_id))
                            return
                        if action == "enroll":
                            self.json_response(desk.enroll(case_id, body.get("taxon"), body.get("title")))
                            return
                        if action in REVISE_ACTIONS:
                            self.respond_revision(case_id, body)
                            return
                        raise DeskError("找不到该操作。", 404)
                raise DeskError("找不到该操作。", 404)
            except (DeskError, MeasurementError) as exc:
                self.json_response({"error": str(exc)}, exc.status)
            except DrawingError as exc:
                self.json_response({"error": str(exc)}, 422)

    return Handler


def main():
    options = argparse.ArgumentParser(description="启动叶形辨识台")
    options.add_argument("--host", default="127.0.0.1")
    options.add_argument("--port", default=8080, type=int)
    options.add_argument("--db", default="var/leafprofile.sqlite3")
    args = options.parse_args()
    with ThreadingHTTPServer((args.host, args.port), handler_for(Desk(Store(args.db)))) as server:
        print(f"LeafProfile http://{args.host}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

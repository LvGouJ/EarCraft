import json
import sqlite3
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from .api import APIError, MAX_UPLOAD_BYTES, parse_byte_range
from .config import DEFAULT_HOST, MIME_TYPES
from .network import is_private_or_loopback_host

MAX_REQUEST_BYTES = ((MAX_UPLOAD_BYTES + 2) // 3) * 4 + 1024 * 1024
_RESOURCES = {"clips": "clip", "points": "point", "tasks": "task"}


@dataclass
class FileSlice:
    path: Path
    start: int
    length: int

    def chunks(self):
        with self.path.open("rb") as media:
            media.seek(self.start)
            remaining = self.length
            while remaining:
                chunk = media.read(min(remaining, 64 * 1024))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk


@dataclass
class HTTPResult:
    status: int
    headers: dict
    body: bytes | FileSlice


def _json_response(data, status=200):
    content = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return HTTPResult(status, {
        "Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(content)),
    }, content)


def _file_response(path, range_header):
    if not path.is_file():
        raise APIError(404, "找不到文件")
    byte_range = parse_byte_range(range_header, path.stat().st_size)
    status = byte_range["status"]
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(byte_range["length"]),
        "Content-Type": MIME_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        "X-Content-Type-Options": "nosniff",
    }
    if "content_range" in byte_range:
        headers["Content-Range"] = byte_range["content_range"]
    body = b"" if status == 416 else FileSlice(path, byte_range["start"], byte_range["length"])
    return HTTPResult(status, headers, body)


def _object(value):
    if not isinstance(value, dict):
        raise APIError(400, "请求内容须为 JSON 对象")
    return value


def _json_body(body, content_type=""):
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type and media_type != "application/json":
        raise APIError(415, "请使用 application/json")
    return _object(json.loads(body.decode("utf-8-sig")))


def _multipart_body(content_type, body):
    if "\n" in content_type or "\r" in content_type:
        raise APIError(400, "无效的 multipart 请求")
    prefix = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii")
    message = BytesParser(policy=policy.default).parsebytes(prefix + body)
    if not message.is_multipart() or message.defects:
        raise APIError(400, "无效的 multipart 请求")
    payload = None
    filename = None
    media = None
    for part in message.iter_parts():
        if part.is_multipart() or part.defects or part.get_content_disposition() != "form-data":
            raise APIError(400, "无效的 multipart 字段")
        name = part.get_param("name", header="content-disposition")
        data = part.get_payload(decode=True)
        if name in ("media", "file", "audio"):
            if filename is not None or not part.get_filename():
                raise APIError(400, "只接受一个带文件名的媒体字段")
            filename, media = part.get_filename(), data
        elif name in ("payload", "metadata", "clip"):
            if payload is not None:
                raise APIError(400, "只接受一个 JSON 元数据字段")
            payload = _json_body(data)
            if name == "clip" and "clip" not in payload:
                payload = {"clip": payload}
        else:
            raise APIError(400, "未知 multipart 字段")
    return {} if payload is None else payload, filename, media


def _require_record(value):
    if value is None or value is False:
        raise APIError(404, "找不到记录")
    return value


def _api_route(service, method, path, query, headers, body):
    content_type = headers.get("content-type", "")
    read_routes = {
        "/api/health": service.health,
        "/api/network-info": service.network_info,
        "/api/stats": service.stats,
        "/api/packs": service.list_packs,
        "/api/tools/probe": service.tools_probe,
    }
    if path in read_routes and method == "GET":
        return _json_response(read_routes[path]())
    if method == "GET" and (path == "/api/session-plan" or path.startswith("/api/session-plan/")):
        pack_id = unquote(path.removeprefix("/api/session-plan/")) if path != "/api/session-plan" else query.get("pack_id")
        if not pack_id:
            raise APIError(400, "缺少 pack_id")
        return _json_response(service.session_plan(pack_id))
    if method == "POST" and path == "/api/import/parse-subtitles":
        return _json_response(service.import_parse_subtitles(_json_body(body, content_type)))
    if method == "POST" and path == "/api/import/draft-transcript":
        return _json_response(service.draft_transcript(_json_body(body, content_type)))
    if method == "POST" and path == "/api/import/commit":
        if content_type.split(";", 1)[0].strip().lower() == "multipart/form-data":
            payload, filename, media = _multipart_body(content_type, body)
            return _json_response(service.import_commit(payload, media_filename=filename, media_bytes=media), 201)
        return _json_response(service.import_commit(_json_body(body, content_type)), 201)
    if path == "/api/attempts":
        if method == "GET":
            return _json_response(service.list_attempts(**query))
        if method == "POST":
            return _json_response(service.submit_attempt(_json_body(body, content_type)), 201)

    resource, _, record_id = path.removeprefix("/api/").partition("/")
    if resource in _RESOURCES:
        singular = _RESOURCES[resource]
        if not record_id:
            if method == "GET":
                return _json_response(getattr(service, f"list_{resource}")(**query))
            if method == "POST":
                return _json_response(getattr(service, f"create_{singular}")(_json_body(body, content_type)), 201)
        elif "/" not in record_id:
            record_id = unquote(record_id)
            if method == "GET":
                return _json_response(_require_record(getattr(service, f"get_{singular}")(record_id)))
            if method in ("PUT", "PATCH"):
                updated = getattr(service, f"update_{singular}")(record_id, _json_body(body, content_type))
                return _json_response(_require_record(updated))
            if method == "DELETE":
                if resource == "clips":
                    cascade = query.get("cascade", "").lower() in ("1", "true", "yes")
                    _require_record(service.delete_clip(record_id, cascade=cascade))
                else:
                    _require_record(getattr(service, f"delete_{singular}")(record_id))
                return HTTPResult(204, {}, b"")
        raise APIError(405, "该资源不支持此请求方法")
    raise APIError(404, "找不到 API")


def dispatch_request(service, method, target, headers, body=b""):
    try:
        parsed = urlsplit(target)
        path = parsed.path
        if method == "HEAD":
            method = "GET"
        if path.startswith("/api/"):
            if method in ("POST", "PUT", "PATCH", "DELETE"):
                origin = headers.get("origin")
                if origin:
                    try:
                        origin_host = urlsplit(origin).hostname
                        req_host = urlsplit("//" + headers.get("host", "")).hostname
                    except ValueError:
                        raise APIError(403, "写入请求须来自同源本机或局域网页面") from None
                    if not getattr(service, "allow_lan", False):
                        if origin_host not in (DEFAULT_HOST, "localhost"):
                            raise APIError(403, "写入请求须来自本机页面")
                    else:
                        if origin_host not in (DEFAULT_HOST, "localhost") and not (
                            is_private_or_loopback_host(origin_host) and origin_host == req_host
                        ):
                            raise APIError(403, "写入请求须来自同源本机或局域网页面")
            query = dict(parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=50))
            return _api_route(service, method, path, query, headers, body)
        if method != "GET":
            raise APIError(405, "该资源不支持此请求方法")
        if path.startswith("/media/"):
            file_path = service.resolve_media_path(path.removeprefix("/media/"))
        else:
            subpath = path.removeprefix("/static/") if path.startswith("/static/") else path.lstrip("/")
            file_path = service.resolve_static_path(subpath or "index.html")
        return _file_response(file_path, headers.get("range"))
    except APIError as error:
        return _json_response({"error": str(error)}, error.status)
    except sqlite3.IntegrityError:
        return _json_response({"error": "记录冲突、关联记录不存在或仍有记录引用此数据"}, 409)
    except (ValueError, TypeError, KeyError, OverflowError, sqlite3.ProgrammingError) as error:
        return _json_response({"error": str(error)}, 400)
    except FileNotFoundError:
        return _json_response({"error": "找不到文件"}, 404)
    except OSError:
        return _json_response({"error": "无法访问本地文件"}, 500)


def create_stdlib_server(service, host, port, *, allow_lan=False):
    if not allow_lan and host != DEFAULT_HOST:
        raise ValueError(f"EarCraft 仅允许绑定 {DEFAULT_HOST}")

    if allow_lan and host not in (DEFAULT_HOST, "0.0.0.0") and not is_private_or_loopback_host(host):
        raise ValueError("LAN 模式仅允许绑定本机或私有局域网地址")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _handle(self):
            headers = {name.lower(): value for name, value in self.headers.items()}
            if len(self.headers.get_all("Range", [])) > 1:
                headers["range"] = ", ".join(self.headers.get_all("Range"))
            length_header = headers.get("content-length", "0")
            length_digits = length_header.lstrip("0") or "0"
            if (
                headers.get("transfer-encoding") or len(self.headers.get_all("Content-Length", [])) > 1
                or not length_header.isascii() or not length_header.isdecimal()
            ):
                result = _json_response({"error": "请求长度无效"}, 400)
                self.close_connection = True
            elif len(length_digits) > len(str(MAX_REQUEST_BYTES)) or int(length_digits) > MAX_REQUEST_BYTES:
                result = _json_response({"error": "请求超过大小上限"}, 413)
                self.close_connection = True
            else:
                length = int(length_digits)
                body = self.rfile.read(length) if length else b""
                if len(body) != length:
                    result = _json_response({"error": "请求内容不完整"}, 400)
                    self.close_connection = True
                else:
                    result = dispatch_request(service, self.command, self.path, headers, body)
            self.send_response(result.status)
            for name, value in result.headers.items():
                self.send_header(name, value)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                try:
                    if isinstance(result.body, FileSlice):
                        for chunk in result.body.chunks():
                            self.wfile.write(chunk)
                    elif result.body:
                        self.wfile.write(result.body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _handle

    return ThreadingHTTPServer((host, port), Handler)


def create_starlette_app(service):
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import Response, StreamingResponse
    from starlette.routing import Route

    async def endpoint(request):
        headers = dict(request.headers)
        ranges = request.headers.getlist("range")
        if len(ranges) > 1:
            headers["range"] = ", ".join(ranges)
        body = bytearray()
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > MAX_REQUEST_BYTES:
                    result = _json_response({"error": "请求超过大小上限"}, 413)
                    return Response(result.body, result.status, headers=result.headers)
        raw_path = request.scope.get("raw_path") or request.url.path.encode("utf-8")
        target = raw_path.decode("utf-8")
        query = request.scope.get("query_string", b"")
        if query:
            target += "?" + query.decode("utf-8")
        result = await run_in_threadpool(dispatch_request, service, request.method, target, headers, body)
        if request.method == "HEAD":
            return Response(b"", result.status, headers=result.headers)
        if isinstance(result.body, FileSlice):
            return StreamingResponse(result.body.chunks(), result.status, headers=result.headers)
        return Response(result.body, result.status, headers=result.headers)

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    return Starlette(routes=[Route("/{path:path}", endpoint, methods=methods)])

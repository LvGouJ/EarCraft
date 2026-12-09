import argparse
from importlib import import_module

from earcraft.api import EarCraftService
from earcraft.config import DATA_DIR, DEFAULT_HOST, DEFAULT_PORT, MEDIA_DIR, STATIC_DIR
from earcraft.network import _lan_ipv4
from earcraft.web_app import create_starlette_app, create_stdlib_server


def _optional_module(name):
    try:
        return import_module(name)
    except ModuleNotFoundError as error:
        if error.name != name:
            raise
        return None


def _seed_if_empty(db):
    if any(db.count().values()):
        return
    seed_module = _optional_module("earcraft.seed")
    if seed_module is None:
        return
    for name in ("seed_db", "seed_demo_data", "seed"):
        seed = getattr(seed_module, name, None)
        if callable(seed):
            seed(db)
            return
    raise RuntimeError("earcraft.seed 须提供 seed_db(db)、seed_demo_data(db) 或 seed(db)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="启动本机 EarCraft")
    parser.add_argument("--host", default=None)
    parser.add_argument("--lan", action="store_true", help="允许同一局域网的手机和平板连接")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--engine", choices=("auto", "starlette", "stdlib"), default="auto")
    args = parser.parse_args(argv)
    bind_host = args.host if args.host is not None else ("0.0.0.0" if args.lan else DEFAULT_HOST)
    if not args.lan and bind_host != DEFAULT_HOST:
        parser.error(f"EarCraft 仅允许绑定 {DEFAULT_HOST}")
    if args.lan and bind_host not in (DEFAULT_HOST, "0.0.0.0") and not _lan_ipv4(bind_host):
        parser.error("--lan 仅允许绑定 0.0.0.0、127.0.0.1 或私有局域网 IPv4")
    if not 0 <= args.port <= 65535:
        parser.error("端口须在 0 到 65535 之间")

    uvicorn = None
    if args.engine != "stdlib":
        starlette = _optional_module("starlette")
        uvicorn = _optional_module("uvicorn")
        if starlette is None or uvicorn is None:
            uvicorn = None
            if args.engine == "starlette":
                parser.error("Starlette 引擎需要 Starlette 和 Uvicorn")
    service = EarCraftService(DATA_DIR / "earcraft.sqlite3", MEDIA_DIR, STATIC_DIR)
    service.configure_network(allow_lan=args.lan, bind_host=bind_host, port=args.port)

    def show_urls():
        print(f"本机访问：http://{DEFAULT_HOST}:{service.port}/", flush=True)
        info = service.network_info()
        for url in info["urls"]:
            print(f"安卓手机 / 鸿蒙平板：{url}", flush=True)
        if args.lan:
            print(info.get("enable_hint", "请连接同一 Wi-Fi，并允许 Windows 防火墙的专用网络入站访问。"), flush=True)

    try:
        _seed_if_empty(service.db)
        if uvicorn is not None:
            show_urls()
            uvicorn.run(create_starlette_app(service), host=bind_host, port=args.port)
        else:
            with create_stdlib_server(service, bind_host, args.port, allow_lan=args.lan) as httpd:
                service.port = httpd.server_port
                show_urls()
                print(f"EarCraft (stdlib) http://{DEFAULT_HOST}:{httpd.server_port}", flush=True)
                try:
                    httpd.serve_forever()
                except KeyboardInterrupt:
                    pass
    finally:
        service.db.close()


if __name__ == "__main__":
    main()

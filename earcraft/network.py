"""Local network discovery and offline QR Model 2, byte mode, level L."""
import ipaddress
import socket


def pick_available_port(host: str, preferred_port: int, *, max_attempts: int = 50) -> int:
    if preferred_port == 0:
        return 0
    if not 1 <= preferred_port <= 65535 or max_attempts < 1:
        raise ValueError("端口须在 1 到 65535 之间，探测次数须为正数")
    for port in range(preferred_port, min(65536, preferred_port + max_attempts)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return probe.getsockname()[1]


def _lan_ipv4(host):
    try:
        ip = ipaddress.ip_address(host)
        return (ip.version == 4 and ip.is_private and not ip.is_loopback
                and not ip.is_link_local and not ip.is_multicast and not ip.is_unspecified
                and any(ip in net for net in _RFC1918))
    except (ValueError, TypeError):
        return False


_RFC1918 = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_private_or_loopback_host(hostname: str | None) -> bool:
    return hostname in ("localhost", "127.0.0.1", "::1") or _lan_ipv4(hostname)


def detect_lan_ipv4_addresses() -> list[str]:
    candidates = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # UDP connect selects a route without sending a datagram.
            probe.connect(("192.0.2.1", 80))
            candidates.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        candidates.extend(row[4][0] for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return list(dict.fromkeys(ip for ip in candidates if _lan_ipv4(ip)))


def _gf_mul(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        a <<= 1
        if a & 256:
            a ^= 0x11D
        b >>= 1
    return result


def _qr_matrix(text):
    """Versions 1–4 L each use one Reed–Solomon block; fixed legal mask 0."""
    raw = text.encode("utf-8")
    for version, (capacity, ecc) in enumerate(((19, 7), (34, 10), (55, 15), (80, 20)), 1):
        if 12 + len(raw) * 8 <= capacity * 8:
            break
    else:
        raise ValueError("二维码内容超过 Version 4-L Byte 模式容量（78 字节）")
    bits = [0, 1, 0, 0]
    bits += [(len(raw) >> i) & 1 for i in range(7, -1, -1)]
    for byte in raw:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    data = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    while len(data) < capacity:
        data.append((0xEC, 0x11)[(len(data) - len(bits) // 8) % 2])
    generator = [1]
    root = 1
    for _ in range(ecc):
        product = [0] * (len(generator) + 1)
        for i, coefficient in enumerate(generator):
            product[i] ^= coefficient
            product[i + 1] ^= _gf_mul(coefficient, root)
        generator = product
        root = _gf_mul(root, 2)
    remainder = data + [0] * ecc
    for i in range(len(data)):
        coefficient = remainder[i]
        for j, value in enumerate(generator):
            remainder[i + j] ^= _gf_mul(coefficient, value)
    codewords = data + remainder[-ecc:]
    stream = [(byte >> i) & 1 for byte in codewords for i in range(7, -1, -1)]
    size = 17 + version * 4
    matrix = [[False] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def put(x, y, value):
        matrix[y][x] = bool(value)
        reserved[y][x] = True

    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    for i in range(8, size - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    if version > 1:
        center = size - 7
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                put(center + dx, center + dy, max(abs(dx), abs(dy)) != 1)
    # ECC L = 01, mask = 000; BCH(15,5), XOR format mask 0x5412.
    fmt = 8 << 10
    for i in range(14, 9, -1):
        if fmt & (1 << i):
            fmt ^= 0x537 << (i - 10)
    fmt = ((8 << 10) | fmt) ^ 0x5412
    for i in range(15):
        bit = (fmt >> i) & 1
        if i < 6:
            put(8, i, bit)
        elif i < 8:
            put(8, i + 1, bit)
        elif i == 8:
            put(7, 8, bit)
        else:
            put(14 - i, 8, bit)
        if i < 8:
            put(size - 1 - i, 8, bit)
        else:
            put(8, size - 15 + i, bit)
    put(8, size - 8, True)
    index = 0
    right = size - 1
    upward = True
    while right >= 1:
        if right == 6:
            right -= 1
        for y in (range(size - 1, -1, -1) if upward else range(size)):
            for x in (right, right - 1):
                if not reserved[y][x]:
                    bit = stream[index] if index < len(stream) else 0
                    put(x, y, bit ^ ((x + y) % 2 == 0))
                    index += 1
        upward = not upward
        right -= 2
    return matrix


def render_qr_svg(text: str) -> str:
    matrix = _qr_matrix(text)
    size = len(matrix) + 8  # Four-module quiet zone on every side.
    path = "".join(f"M{x + 4},{y + 4}h1v1h-1z" for y, row in enumerate(matrix)
                   for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            'role="img" aria-label="局域网访问二维码" shape-rendering="crispEdges">'
            f'<path fill="#fff" d="M0,0h{size}v{size}H0z"/>'
            f'<path fill="#000" d="{path}"/></svg>')

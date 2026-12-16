#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
refresh_sub.py —— 维护一份 Padavan 能直接订阅的 ss 节点列表（sub.txt / sub_plain.txt）。

源分三类：
  1. 存量池：pool.txt（仓库里，节点原文，一行一条 ss://）—— 直通，不在海外重测
  2. sources.txt：你自己往里加的订阅地址，一行一个 —— 枚举出节点也直通
  3. FREE_SOURCES：免费公开源 —— 只在 mixed/free 模式下拿海外测点跑一圈补位

想删节点：直接从 pool.txt 里删那一行（或从 sources.txt 删那一行）即可。
（之前还有一个 aka 短链兼底，已去掉：不去掉的话删了也会被它拉回来）

模式：
  pool   （默认）pool.txt + sources.txt 直通
  mixed  存量池直通 + 免费源测过的补位
  free   只走免费源

用法：
  python3 refresh_sub.py
  python3 refresh_sub.py --mode mixed -n 16
  python3 refresh_sub.py --mode free --max-test 200
  python3 refresh_sub.py --sources my.txt --xray ./xray

依赖：python3、curl、xray（Xray-core）。
"""

import argparse
import base64
import binascii
import concurrent.futures as cf
import json
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))

# ----------------------------------------------------------------------------
# 存量池：仓库里的 pool.txt，里面是节点原文（一行一条 ss://）
# 唯一源，删哪行哪行就真的没了
# ----------------------------------------------------------------------------
POOL_SOURCES = [
    "pool.txt",
]

# 你自己后续添加的订阅地址（一行一个），节点直通
EXTRA_SOURCES_FILE = "sources.txt"

# 免费公开源（只能证明「海外能连」，国内能否用不保证，默认不参与）
FREE_SOURCES = [
    "https://raw.githubusercontent.com/free-nodes/v2rayfree/main/sub",
    "https://cdn.jsdelivr.net/gh/free18/v2ray@main/v.txt",
    "https://www.ermao.net/sub/v2ray/ermao.net",
    "https://www.xrayvip.com/free.txt",
    "https://raw.githubusercontent.com/Pawdroid/Free-servers/main/sub",
    "https://raw.githubusercontent.com/chaishpish/free_server_v2ray/main/@TFMTProto",
    "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/v2ray-base64.txt",
    "https://raw.githubusercontent.com/0xRadikal/Free-v2ray-Configs/main/verified/configs_base64.txt",
    "https://raw.githubusercontent.com/MatinGhanbari/v2ray-configs/main/subscriptions/v2ray/super-sub.txt",
]

SOURCES = POOL_SOURCES + FREE_SOURCES

# Padavan 里 shadowsocks-libev 3.3.x 能跑的加密方式（SS2022 的 2022-blake3-* 不行）
SUPPORTED_METHODS = {
    "aes-256-gcm", "aes-192-gcm", "aes-128-gcm",
    "chacha20-ietf-poly1305", "xchacha20-ietf-poly1305",
    "chacha20-ietf", "chacha20",
    "aes-256-cfb", "aes-192-cfb", "aes-128-cfb",
    "aes-256-ctr", "aes-192-ctr", "aes-128-ctr",
    "camellia-256-cfb", "camellia-192-cfb", "camellia-128-cfb",
    "bf-cfb", "rc4-md5", "salsa20",
}

SS_RE = re.compile(r"ss://[^\s\"'<>]+")
# 走 443 + TLS，一次性验证「端口通」和「HTTPS 能转发」。
# xrayvip 那批就是 80 端口 204 正常、443 全挂，用 http 测会全部误判为可用。
TEST_URL = "https://www.gstatic.com/generate_204"


def b64pad(s: str) -> str:
    s = s.strip().replace("-", "+").replace("_", "/")
    return s + "=" * (-len(s) % 4)


def b64decode_any(s: str):
    try:
        raw = base64.b64decode(b64pad(s), validate=False)
    except (binascii.Error, ValueError):
        return None
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def parse_ss(link: str):
    try:
        return _parse_ss(link)
    except Exception:
        return None


def _parse_ss(link: str):
    body = link[5:].split("#", 1)[0]
    name = unquote(link.split("#", 1)[1]) if "#" in link else ""
    body = body.split("?", 1)[0].rstrip("/")
    method = password = host = port = None
    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        dec = b64decode_any(userinfo)
        if dec and ":" in dec:
            method, password = dec.split(":", 1)
        elif ":" in userinfo:
            method, password = userinfo.split(":", 1)
        if ":" in hostport:
            host, port = hostport.rsplit(":", 1)
    else:
        dec = b64decode_any(body)
        if not dec or "@" not in dec:
            return None
        userinfo, hostport = dec.rsplit("@", 1)
        if ":" not in userinfo:
            return None
        method, password = userinfo.split(":", 1)
        host, port = hostport.rsplit(":", 1)
    if not all([method, password, host, port]):
        return None
    try:
        port = int(port)
    except ValueError:
        return None
    if not (0 < port < 65536):
        return None
    method = method.strip().lower()
    host = host.strip("[]")
    if method not in SUPPORTED_METHODS:
        return None
    return {
        "name": name or f"{host}:{port}", "host": host, "port": port,
        "method": method, "password": password, "link": link.strip(),
    }


def fetch(src: str, timeout=25) -> str:
    """支持本地文件和 http(s)。"""
    if src.startswith("http://") or src.startswith("https://"):
        req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    else:
        p = src if os.path.isabs(src) else os.path.join(HERE, src)
        with open(p, "rb") as f:
            raw = f.read()
    text = raw.decode("utf-8", errors="ignore")
    if "ss://" not in text:                      # 整份 base64 的订阅
        dec = b64decode_any(text)
        if dec and "ss://" in dec:
            text = dec
    return text


def read_extra_sources():
    p = os.path.join(HERE, EXTRA_SOURCES_FILE)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line)
    return out


def make_cfg(node, port):
    return {
        "log": {"loglevel": "error"},
        "inbounds": [{"port": port, "listen": "127.0.0.1", "protocol": "socks",
                      "settings": {"auth": "noauth", "udp": False}}],
        "outbounds": [{"protocol": "shadowsocks", "settings": {"servers": [{
            "address": node["host"], "port": node["port"],
            "method": node["method"], "password": node["password"]}]}}],
    }


def test_node(args):
    node, port, xray, timeout, url = args
    cfg_path = proc = None
    try:
        fd, cfg_path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(make_cfg(node, port), f)
        proc = subprocess.Popen([xray, "-c", cfg_path],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 6
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                return node, False, 0.0, "xray 起不来"
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)
        if not ready:
            return node, False, 0.0, "socks 未就绪"
        t0 = time.time()
        r = subprocess.run(
            ["curl", "-s", "-o", os.devnull, "-w", "%{http_code}", "-m", str(timeout),
             "--socks5-hostname", f"127.0.0.1:{port}", url],
            capture_output=True, text=True, timeout=timeout + 3)
        cost = time.time() - t0
        code = (r.stdout or "").strip()
        ok = code in ("200", "204")
        return node, ok, cost, f"HTTP {code or 'timeout'}"
    except Exception as e:
        return node, False, 0.0, f"异常 {type(e).__name__}"
    finally:
        if proc and proc.poll() is None:
            try:
                proc.kill(); proc.wait(timeout=2)
            except Exception:
                pass
        if cfg_path and os.path.exists(cfg_path):
            try:
                os.unlink(cfg_path)
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", help="自定义源清单文件（一行一个 URL，全部当免费源）")
    ap.add_argument("--mode", choices=["pool", "mixed", "free"], default="pool",
                    help="pool=只用存量池(默认) / mixed=存量池+免费源补位 / free=只用免费源")
    ap.add_argument("-n", "--top", type=int, default=12, help="最终最多保留几个节点（默认 12）")
    ap.add_argument("--max-test", type=int, default=150, help="最多测多少个候选（默认 150）")
    ap.add_argument("--workers", type=int, default=8, help="并发（默认 8）")
    ap.add_argument("--timeout", type=int, default=8, help="单节点超时（默认 8s）")
    ap.add_argument("--xray", default=os.path.join(HERE, "xray"), help="xray 可执行文件路径")
    ap.add_argument("--outdir", default=HERE, help="输出目录")
    ap.add_argument("--base-port", type=int, default=20000)
    args = ap.parse_args()

    if not os.path.exists(args.xray):
        sys.exit(f"找不到 xray: {args.xray}，用 --xray 指定路径")

    if args.sources:
        with open(args.sources, encoding="utf-8") as f:
            src_list = [(l.strip(), 1) for l in f
                        if l.strip() and not l.startswith("#")]
    elif args.mode == "free":
        src_list = [(s, 1) for s in FREE_SOURCES]
    else:
        extras = read_extra_sources()
        src_list = ([(s, 0) for s in POOL_SOURCES]
                    + [(s, 0) for s in extras]
                    + [(s, 1) for s in FREE_SOURCES])
        if extras:
            print(f"[0] sources.txt 里有 {len(extras)} 个你添加的订阅地址")

    # ---- 1. 抓取 ----
    nodes, seen = [], set()
    print(f"[1/4] 抓取 {len(src_list)} 个源")
    for i, (src, prio) in enumerate(src_list, 1):
        try:
            text = fetch(src)
        except Exception as e:
            print(f"      ({i}) 失败 {src[:58]} -> {type(e).__name__}")
            continue
        cnt = 0
        for link in SS_RE.findall(text):
            n = parse_ss(link)
            if not n:
                continue
            key = (n["host"], n["port"], n["method"], n["password"])
            if key in seen:
                continue
            seen.add(key)
            n["prio"] = prio
            nodes.append(n)
            cnt += 1
        print(f"      ({i}) +{cnt:3d}  {'池' if prio == 0 else '免'}  {src[:58]}")

    print(f"      去重后共 {len(nodes)} 个 ss 节点")
    if not nodes:
        sys.exit("一个 ss 节点都没抓到，检查源是否失效")

    # ---- 2. 选节点 ----
    pool = [n for n in nodes if n.get("prio") == 0]
    others = [n for n in nodes if n.get("prio") != 0]

    chosen = []
    if args.mode in ("pool", "mixed") and pool:
        chosen = [(n, 0.0) for n in pool]
        print(f"[2/4] 存量池 + sources.txt 直通 {len(chosen)} 个（国内已验证，不在海外重测）")
    elif args.mode != "free":
        print("[2/4] 存量池为空，退到免费源")

    slots = max(0, args.top - len(chosen))
    if slots > 0 and others:
        random.shuffle(others)
        cand = others[:max(1, args.max_test)]
        print(f"[2/4] 连通性测试 {len(cand)} 个（并发 {args.workers}，"
              f"每个 {args.timeout}s）")
        tasks = [(n, args.base_port + i, args.xray, args.timeout, TEST_URL)
                 for i, n in enumerate(cand)]
        ok_nodes, done = [], 0
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            for node, ok, cost, info in ex.map(test_node, tasks):
                done += 1
                print(f"      [{done}/{len(cand)}] {'OK ' if ok else '   '}"
                      f"{node['host']}:{node['port']:<6} {cost:5.1f}s {info}")
                if ok:
                    ok_nodes.append((node, cost))
        ok_nodes.sort(key=lambda x: x[1])
        chosen += ok_nodes[:slots]

    print(f"[3/4] 本轮入选 {len(chosen)} 个")
    if not chosen:
        sys.exit("这一轮没选出节点：存量池为空，免费源也没测出能用的")

    # ---- 3. 输出 ----
    os.makedirs(args.outdir, exist_ok=True)
    plain = os.path.join(args.outdir, "sub_plain.txt")
    sub = os.path.join(args.outdir, "sub.txt")
    lines = []
    for node, _ in chosen:
        userinfo = base64.b64encode(
            f"{node['method']}:{node['password']}".encode()).decode().rstrip("=")
        name = node["name"].replace(" ", "_")
        lines.append(f"ss://{userinfo}@{node['host']}:{node['port']}#{name}")

    with open(plain, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    blob = base64.b64encode(("\n".join(lines) + "\n").encode())
    with open(sub, "wb") as f:
        f.write(blob + b"\n")

    print(f"[4/4] 输出：{sub}（base64）、{plain}（明文）")
    for node, cost in chosen:
        tag = "池" if cost == 0.0 else f"{cost:5.2f}s"
        print(f"  {tag:>8}  {node['host']}:{node['port']}  {node['method']}")


if __name__ == "__main__":
    main()

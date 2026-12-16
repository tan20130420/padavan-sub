#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
refresh_sub.py —— 从一堆免费订阅源里捞 ss 节点，真跑一遍筛出能用的，
生成一份 Padavan 路由器能直接订阅的文件。

流程：抓 → 解析 ss:// → 过滤加密方式 → 去重 → xray 起 socks5 真发 HTTPS 请求
     → 按延迟排序取前 N 个 → 输出 sub.txt（base64 订阅）+ sub_plain.txt（明文）

用法：
  python3 refresh_sub.py                      # 用脚本里 SOURCES 默认源
  python3 refresh_sub.py -n 15                # 只要前 15 个可用节点
  python3 refresh_sub.py --max-test 60        # 最多测 60 个候选（省时间）
  python3 refresh_sub.py --sources my.txt     # 自己列源，一行一个
  python3 refresh_sub.py --xray ./xray        # 指定 xray 路径

依赖：python3、curl、xray（Xray-core）。Windows 下命令是 python + curl.exe（Win10 自带）。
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

# ----------------------------------------------------------------------------
# 源列表：这些都是「固定 URL」，路由器可以直接长期订阅
# 带日期变量的源（如 xxx/sub/20261102-v2ray.txt）不适合，别放进来
# ----------------------------------------------------------------------------
SOURCES = [
    # 自己的存量池（当前在用的那批，先测它们，挂了才靠下面的源补新的）
    "https://aka.doubaocdn.com/s/SiXPzjEEBM",
    # 免费公开源（多为国外节点，量大但死亡率高）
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
# 走 443 + TLS，一次性验证「端口通」和「HTTPS 能转发」两件事。
# 之前 xrayvip 那批就是 http 204 通过、https 全挂，所以必须用 https 测。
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
    req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    text = raw.decode("utf-8", errors="ignore")
    if "ss://" not in text:                      # 整份 base64 的订阅
        dec = b64decode_any(text)
        if dec and "ss://" in dec:
            text = dec
    return text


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
    ap.add_argument("--sources", help="自定义源清单文件（一行一个 URL）")
    ap.add_argument("-n", "--top", type=int, default=12, help="最终保留几个节点（默认 12）")
    ap.add_argument("--max-test", type=int, default=150, help="最多测多少个候选（默认 150）")
    ap.add_argument("--workers", type=int, default=8, help="并发（默认 8）")
    ap.add_argument("--timeout", type=int, default=8, help="单节点超时（默认 8s）")
    ap.add_argument("--xray", default="./xray", help="xray 可执行文件路径")
    ap.add_argument("--outdir", default=".", help="输出目录")
    ap.add_argument("--base-port", type=int, default=20000)
    args = ap.parse_args()

    if not os.path.exists(args.xray):
        sys.exit(f"找不到 xray: {args.xray}，用 --xray 指定路径")

    sources = SOURCES
    if args.sources:
        with open(args.sources, encoding="utf-8") as f:
            sources = [l.strip() for l in f if l.strip() and not l.startswith("#")]

    # ---- 1. 抓取 ----
    nodes, seen = [], set()
    print(f"[1/4] 抓取 {len(sources)} 个订阅源")
    for i, src in enumerate(sources, 1):
        try:
            text = fetch(src)
        except Exception as e:
            print(f"      ({i}) 失败 {src[:60]} -> {type(e).__name__}")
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
            n["prio"] = 0 if i == 1 else 1   # 第 1 个源是自建存量池，优先重测
            nodes.append(n)
            cnt += 1
        print(f"      ({i}) +{cnt:3d}  {src[:60]}")

    print(f"      去重后可用格式的 ss 节点共 {len(nodes)} 个")

    if not nodes:
        sys.exit("一个 ss 节点都没抓到，检查源是否失效")

    # ---- 2. 抽样测试（免费源死节点多，测全量太慢）----
    random.shuffle(nodes)
    nodes.sort(key=lambda x: x.get("prio", 1))   # 存量池优先，其余随机
    cand = nodes[:max(1, args.max_test)]
    print(f"[2/4] 真实连通性测试 {len(cand)} 个（并发 {args.workers}，"
          f"每个 {args.timeout}s，测 {TEST_URL}）")

    tasks = [(n, args.base_port + i, args.xray, args.timeout, TEST_URL)
             for i, n in enumerate(cand)]
    good, done = [], 0
    with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for node, ok, cost, info in ex.map(test_node, tasks):
            done += 1
            print(f"      [{done}/{len(cand)}] {'OK ' if ok else '   '}"
                  f"{node['host']}:{node['port']:<6} {cost:5.1f}s {info}")
            if ok:
                good.append((node, cost))

    good.sort(key=lambda x: x[1])
    good = good[:args.top]
    print(f"[3/4] 可用 {len(good)} 个（已按延迟排序取前 {args.top}）")
    if not good:
        sys.exit("这一轮没有能出网的节点。免费源就是这样，过一会儿再跑一次。")

    # ---- 3. 输出 ----
    os.makedirs(args.outdir, exist_ok=True)
    plain = os.path.join(args.outdir, "sub_plain.txt")
    sub = os.path.join(args.outdir, "sub.txt")
    lines = []
    for node, _ in good:
        host = node["host"]
        userinfo = base64.b64encode(
            f"{node['method']}:{node['password']}".encode()).decode().rstrip("=")
        name = node["name"].replace(" ", "_")
        lines.append(f"ss://{userinfo}@{host}:{node['port']}#{name}")

    with open(plain, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    blob = base64.b64encode(("\n".join(lines) + "\n").encode())
    with open(sub, "wb") as f:
        f.write(blob + b"\n")

    print(f"[4/4] 输出：{sub}（base64，路由器直接订阅）")
    print(f"            {plain}（明文，方便自己看）")
    for node, cost in good:
        print(f"  {cost:5.2f}s  {node['host']}:{node['port']}  {node['method']}")


if __name__ == "__main__":
    main()

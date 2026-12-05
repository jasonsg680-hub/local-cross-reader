#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地 AI 自然语音服务（基于 sherpa-onnx / Kokoro 多语言神经语音）
- 完全离线运行，不访问外网
- GET  /health          健康检查
- GET  /voices          音色列表
- GET  /prebuilt/config 电脑预合成参数（音色/模型、采样率、并行路数、语速范围），供手机远程选择
- POST /tts             合成语音，JSON {text, voice, rate, pitch}
                        返回 {audioUrl, audio(base64 wav), format, duration}
- GET  /audio/<name>.wav 读取合成结果
- POST /prebuilt/start  整本书批量预合成为 MP3，JSON {bookId, bookName, voice, rate, units:[text...]}
- GET  /prebuilt/status 查询预合成进度 {bookId, voice}
- GET  /prebuilt/audio  读取预合成音频 {bookId, voice, hash}
- GET  /prebuilt/list   已预合成的书籍列表
- POST /prebuilt/delete 删除某本书的全部预合成音频 {bookId, voice?}（voice 省略则删全部音色）
- /api/*                反向代理到桌面同步服务 127.0.0.1:8765，手机只需连本端口
- GET  /pc-info         返回本机局域网 IP，供手机端一键填入地址
默认端口 8766，监听 0.0.0.0 以便安卓端通过局域网访问。
"""

import argparse
import base64
import hashlib
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
import urllib.error
from urllib.parse import urlparse, unquote, parse_qs

import numpy as np
import soundfile as sf
import sherpa_onnx

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MODEL = os.path.join(HERE, "models", "kokoro-multi-lang-v1_0")
LOG_FILE = os.path.join(HERE, "server.log")

# 手机端「一键更新」用的 APK 路径。运行中的脚本位于 dist/windows/tts/，
# 源码位于 tts/；两处都向上回溯到项目根，再取 dist/android/Reader.apk。
def _apk_path():
    # 逐个候选都要试：运行脚本在 dist/windows/tts，源码在 tts/，
    # 部署目录布局可能不同，多给几层回溯避免漏掉。
    candidates = [
        os.path.join(HERE, "..", "..", "android", "Reader.apk"),
        os.path.join(HERE, "..", "..", "dist", "android", "Reader.apk"),
        os.path.join(HERE, "..", "..", "..", "dist", "android", "Reader.apk"),
        os.path.join(HERE, "..", "dist", "android", "Reader.apk")
    ]
    for p in candidates:
        p = os.path.abspath(p)
        if os.path.isfile(p):
            return p
    return None

# 8766 由 pythonw.exe 启动（本身没有控制台）。Windows 下若子进程不显式
# 指定 CREATE_NO_WINDOW，控制台程序会新建命令行窗口一闪而过——预合成每句
# 调用一次 ffmpeg，于是表现为“老是跳命令行窗口”。统一在此定义并应用到所有
# 子进程创建处。
NO_WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


def hidden_startupinfo():
    """再叠一层 SW_HIDE：有些机器只给 CREATE_NO_WINDOW 仍会闪出控制台。"""
    if os.name != "nt":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return si


# 全局兜底：本进程内任何 subprocess 创建（含 ffmpeg/ffmpy 等第三方库内部调用）
# 都强制补上 CREATE_NO_WINDOW + SW_HIDE。run/call/check_output 内部也走 Popen，
# 因此这一处 patch 覆盖全部调用路径，不必逐库去找漏网之鱼。
if os.name == "nt":
    _RealPopen = subprocess.Popen

    class _HiddenPopen(_RealPopen):
        def __init__(self, *args, **kwargs):
            kwargs["creationflags"] = (kwargs.get("creationflags") or 0) | NO_WINDOW_FLAGS
            si = kwargs.get("startupinfo")
            if si is None:
                si = hidden_startupinfo()
                if si is not None:
                    kwargs["startupinfo"] = si
            elif getattr(si, "dwFlags", None) is not None:
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = subprocess.SW_HIDE
            super().__init__(*args, **kwargs)

    subprocess.Popen = _HiddenPopen


def _find_gpt_package():
    """从源码 tts/ 或 dist/windows/tts/ 向上查找 GPT-SoVITS 整合包。"""
    cur = HERE
    for _ in range(5):
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
        pkg = os.path.join(cur, "ai-voice", "GPT-SoVITS-v5", "GPT-SoVITS-v5-20261006")
        if (os.path.exists(os.path.join(pkg, "launch_api.py")) and
                os.path.exists(os.path.join(pkg, "runtime", "python.exe"))):
            return pkg
    return None


def _port_listening(port, timeout=0.3):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


_gpt_launch_lock = threading.Lock()
_gpt_launch_at = {}      # port -> 上次拉起时间：并发合成线程不能各自启动一遍 launch_api
_gpt_loading_until = {}  # port -> 预计加载完成时间，供 /health 给前端显示「正在加载语音引擎」
_gpt_last_used = {}      # port -> 最后一次真正用到该音色的时间，供空闲回收
_gpt_pid_owner = {}      # 由本服务拉起的 PID -> port；只回收自己起的进程，绝不误杀用户手动启动的

GPT_IDLE_SECONDS = 600   # 空闲 10 分钟释放 GPT 音色进程（数 GB 显存），下次用到会自动重新拉起

# 关窗后的延迟关闭：8765 文件服务随窗口立即停；8766 + GPT 等宽限期到再关。
# 期间 8765 回来（更新重启）就取消，避免重启后重新加载模型等半天。
CLIENT_GRACE_SECONDS = int(os.environ.get("READER_TTS_GRACE_SECONDS", "600") or 600)
MAIN_SERVICE_PORT = int(os.environ.get("READER_MAIN_PORT", "8765") or 8765)
_client_was_up = False       # 是否见过 8765 在线；独立启动的语音服务从未见过则一直常驻
_client_gone_since = 0.0

# 显存回收策略：决定权在服务手上，写进配置文件后与客户端是否在线无关。
GPT_POLICY_FILE = os.path.join(HERE, "gpt_policy.json")
_gpt_policy_lock = threading.Lock()
GPT_AUTO_RELEASE = True  # 默认空闲自动释放；实际值由 load_gpt_policy() 从文件读入


def load_gpt_policy():
    """启动时从配置文件读入显存策略；文件不存在/损坏则保持默认。"""
    global GPT_AUTO_RELEASE
    try:
        with open(GPT_POLICY_FILE, "r", encoding="utf-8") as f:
            GPT_AUTO_RELEASE = bool(json.load(f).get("autoRelease", True))
    except Exception:
        GPT_AUTO_RELEASE = True
    return GPT_AUTO_RELEASE


def save_gpt_policy(auto_release):
    """同时改内存值（回收线程读它，当场生效）和配置文件（重启后仍记得）。"""
    global GPT_AUTO_RELEASE
    auto_release = bool(auto_release)
    with _gpt_policy_lock:
        GPT_AUTO_RELEASE = auto_release
        tmp = GPT_POLICY_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"autoRelease": auto_release}, f, ensure_ascii=False)
            os.replace(tmp, GPT_POLICY_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except Exception:
                pass
    return auto_release


def gpt_touch(port):
    """每次真正用到某 GPT 音色时调用，刷新空闲计时。"""
    _gpt_last_used[int(port or 9880)] = time.time()


def _port_pids(port):
    """查监听某端口的 PID 集合（Windows netstat；失败返回空）。"""
    pids = set()
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                             text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        needle = ":%d" % int(port)
        for line in out.splitlines():
            if needle not in line or "LISTENING" not in line.upper():
                continue
            parts = line.split()
            if parts and parts[-1].isdigit():
                pids.add(int(parts[-1]))
    except Exception:
        pass
    return pids


def gpt_release(port=None, force=False):
    """停掉 GPT-SoVITS 推理进程，释放显存。

    只停两类：本服务亲自拉起并记录在案的 PID；或 force 时用端口反查到的 PID。
    绝不按进程名批量杀，避免误杀用户自己开的 Python/GPT 进程。
    返回被停掉的 PID 列表。
    """
    global _gpt_pid_owner
    targets = set()
    with _gpt_launch_lock:
        if port is None:
            targets.update(_gpt_pid_owner.keys())
            ports = set(_gpt_pid_owner.values()) | set(GPT_MANBO_PORTS) | {9883}
        else:
            port = int(port)
            ports = {port}
            targets.update(p for p, pp in _gpt_pid_owner.items() if pp == port)
        # force/管理器全释放：端口反查兜底，覆盖并非本服务拉起但确在占端口的进程
        if force:
            for pp in ports:
                targets.update(_port_pids(pp))
        if not targets:
            return []
        stopped = []
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for pid in list(targets):
            try:
                # /T 连子进程一起停：launch_api 会派生真正吃显存的 api.py
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=8, creationflags=flags)
                stopped.append(pid)
            except Exception:
                pass
            owned_port = _gpt_pid_owner.pop(pid, None)
            if owned_port is not None:
                _gpt_launch_at.pop(owned_port, None)
        for pp in ports:
            _gpt_loading_until.pop(pp, None)
        log("已释放 GPT 进程，显存回收: PIDs=%s" % stopped)
        return stopped


def gpt_idle_reaper_loop():
    """后台守护：超过 GPT_IDLE_SECONDS 没用到、且没有在跑的预合成任务时释放进程。"""
    while True:
        time.sleep(30)
        try:
            if not GPT_AUTO_RELEASE:
                continue  # 用户明确要求音色常驻，不做任何空闲回收
            prebuilt = getattr(Handler.app, "prebuilt", None) if getattr(Handler, "app", None) else None
            # 有任务在跑/排队就别回收，正在用的音色被停会直接合成失败
            if prebuilt:
                with prebuilt.lock:
                    busy = any(j.get("state") in ("running", "queued", "cancelling")
                               for j in prebuilt.jobs.values())
                if busy:
                    continue
            now = time.time()
            for port in list(_gpt_last_used):
                if now - _gpt_last_used.get(port, 0) < GPT_IDLE_SECONDS:
                    continue
                if not _port_listening(port):
                    continue
                gpt_release(port)
        except Exception:
            pass


def note_client_close():
    """关窗请求：8765 已停时进入延迟关闭；返回 True 表示已接手（不立即释放）。"""
    global _client_was_up, _client_gone_since
    if _port_listening(MAIN_SERVICE_PORT, timeout=0.3):
        return False  # 8765 还在 = 管理器手动点「释放显存」，照旧立即释放
    _client_was_up = True
    if not _client_gone_since:
        _client_gone_since = time.time()
        log("主程序已关闭，%d 秒后关闭语音服务；期间重开主程序会取消" % CLIENT_GRACE_SECONDS)
    return True


def client_exit_watchdog_loop(server):
    """盯 8765：关窗后等宽限期再关语音服务；期间 8765 回来（更新重启）就取消。"""
    global _client_was_up, _client_gone_since
    while True:
        time.sleep(2)
        try:
            if _port_listening(MAIN_SERVICE_PORT, timeout=0.3):
                _client_was_up = True
                _client_gone_since = 0.0
                continue
            if not _client_was_up:
                continue  # 独立启动的语音服务：主程序从未在线，保持常驻
            now = time.time()
            if not _client_gone_since:
                _client_gone_since = now
                log("主程序已关闭，%d 秒后关闭语音服务；期间重开主程序会取消" % CLIENT_GRACE_SECONDS)
                continue
            if now - _client_gone_since < CLIENT_GRACE_SECONDS:
                continue
            # 还有任务在跑就先别关，避免打断预合成/实时合成
            prebuilt = getattr(Handler.app, "prebuilt", None) if getattr(Handler, "app", None) else None
            if prebuilt:
                with prebuilt.lock:
                    if any(j.get("state") in ("running", "queued", "cancelling")
                           for j in prebuilt.jobs.values()):
                        continue
            live = getattr(Handler.app, "live", None) if getattr(Handler, "app", None) else None
            if live and live.get("state") in ("synthesizing", "queued"):
                continue
            log("宽限期到，释放 GPT 并关闭语音服务")
            try:
                gpt_release(force=True)
            except Exception:
                pass
            server.shutdown()
            return
        except Exception:
            pass


def ensure_gpt_sovits(wait_seconds=0, port=9880):
    """按需启动：只有真的用到某个 GPT 音色时，才加载它对应的那套模型。

    不再在软件启动时预热全部底座：v2 与 v4 各占数 GB 显存，不用却一直挂着很浪费。
    同一端口 60 秒内只允许拉起一次，否则并发合成线程会把显存挤爆。
    """
    port = int(port or 9880)
    gpt_touch(port)  # 用到即刷新空闲计时，空闲回收据此判断
    if _port_listening(port):
        return True
    global _gpt_launch_at
    with _gpt_launch_lock:
        now = time.time()
        if now - _gpt_launch_at.get(port, 0) >= 60:
            _gpt_launch_at[port] = now
            _gpt_loading_until[port] = now + 120
            _launch_gpt_locked(port)
    if wait_seconds > 0:
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if _port_listening(port):
                _gpt_loading_until[port] = 0
                return True
            time.sleep(1)
    ready = _port_listening(port)
    if ready:
        _gpt_loading_until[port] = 0
    return ready


def gpt_loading():
    """任一被请求端口仍在加载模型。"""
    now = time.time()
    return any(now < until for until in _gpt_loading_until.values())


def _launch_gpt_locked(port):
    """真正启动 launch_api --port（调用方已持锁）。"""
    pkg = _find_gpt_package()
    if not pkg:
        log("未找到 GPT-SoVITS 整合包，%d 不会启动" % port, "WARN")
        return False
    # 用 pythonw.exe（GUI 子系统）启动整条推理链：不会创建控制台/conhost，
    # 这样即便某些第三方库漏了 CREATE_NO_WINDOW 也不会闪出命令行黑框。
    py = os.path.join(pkg, "runtime", "pythonw.exe")
    if not os.path.isfile(py):
        py = os.path.join(pkg, "runtime", "python.exe")
    launcher = os.path.join(pkg, "launch_api.py")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            [py, "-I", launcher, "--port", str(port)], cwd=pkg, creationflags=flags,
            startupinfo=hidden_startupinfo(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
        )
        # 记下我们亲自拉起的 supervisor PID；释放时只停这些，绝不误杀用户自启的进程。
        _gpt_pid_owner[int(proc.pid)] = int(port)
        log("按需拉起 GPT-SoVITS 端口 %d（模型加载约需 20 秒，supervisor PID=%d）" % (port, proc.pid))
        return True
    except Exception:
        log("按需拉起 GPT-SoVITS %d 失败:\n" % port + traceback.format_exc(), "ERR")
        return False


def log(msg, level="INFO"):
    """写文件日志：pythonw 无控制台，启动失败也要能看到原因。超过 8 MB 自动截断保留尾部。"""
    line = "[%s][%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), level, msg)
    try:
        # 日志无限追加会堆到几十 MB，每次写前检查一次大小，超了保留最后 4 MB
        try:
            if os.path.getsize(LOG_FILE) > 8 * 1024 * 1024:
                with open(LOG_FILE, "rb") as f:
                    f.seek(-4 * 1024 * 1024, os.SEEK_END)
                    tail = f.read()
                with open(LOG_FILE, "wb") as f:
                    f.write(tail)
        except (OSError, ValueError):
            pass
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    try:
        print(line, end="", flush=True)
    except Exception:
        pass

# Kokoro 多语言常见音色顺序（sherpa-onnx 的 sid 与此一致）
VOICE_NAMES = [
    "af_heart", "af_alloy", "af_aoede", "af_bella", "af_jessica",
    "af_kore", "af_nicole", "af_nova", "af_river", "af_sarah",
    "af_sky", "am_adam", "am_michael", "bf_emma", "bf_isabella",
    "bm_george", "bm_lewis", "af_heart_2", "zh_female", "zh_female_2",
    "zh_female_3", "zh_female_4", "zh_female_5", "zh_male", "zh_male_2",
]

# 只保留用户圈定的 GPT 音色；Kokoro 51-53 与其他普通话音色全部下架
KEEP_SIDS = []
# GPT-SoVITS 由 launch_api.py 按显存拉起多个独立进程：单进程内自回归推理被
# Python GIL 串行化，6 路请求也吃不满 GPU；轮询分发到不同进程才能真正并行。
_custom_gpt_url = os.environ.get("READER_GPT_SOVITS_URL", "").rstrip("/")
GPT_MANBO_URLS = ([_custom_gpt_url] if _custom_gpt_url else
                  ["http://127.0.0.1:%d" % p for p in (9880, 9881, 9882)])
GPT_MANBO_URL = GPT_MANBO_URLS[0]  # 兼容旧引用
GPT_MANBO_PORTS = tuple(int(u.rsplit(":", 1)[1]) for u in GPT_MANBO_URLS
                        if u.rsplit(":", 1)[-1].isdigit())
_gpt_rr = itertools.count()

# GPT-SoVITS 零样本音色注册表。
# 关键：发音口音由【模型权重】决定，参考音频只决定音色。统一使用官方中文预训练模型，
#       读中文才标准；赛马娘音色靠日语参考音频克隆音色，但发音同样走中文模型。
# 每个音色 = id, 显示名, 参考音频, 参考文本, 参考语言
# 参考音频素材来源：赛马娘日语(诗歌剧/米浴)、唐语歌中文(开源)、大肥鱼中文(魔搭 3 万下载)、
#                  AISHELL-3 开源中文普通话(男声/女声，5 万下载)。
# 当前 5 个 GPT 音色：大肥鱼甜美女声 / 曼波中文口播 / B 站云希风解说男声 / 巫师财经解说男声 / 诗歌剧。
# 云希风为「本地近似版」：只用开源参考音频克隆相近声线，不冒充微软/剪映官方原声。
# 依据：公开中文配音教程与 B 站/YouTube 配音插件说明都反复提到云希是解说类视频常见男声。
# 巫师财经音色来自用户提供的同名参考音频与配套文本，本地零样本克隆，不联网。
# 诗歌剧是用户提供的 v4 LoRA 微调模型（不是零样本克隆），权重头 04，须走独立的 9883 v4 进程。
# 元组第 6 项为专属推理端口：None=轮询 v2 进程；整数=固定路由到该端口。
GPT_VOICES = [
    # id, 显示名, 参考音频(相对整合包根目录), 参考文本, 参考语言, 专属端口
    ("gpt_dafeiyu",       "大肥鱼·甜美女声",     "refs/cn_dafeiyu.wav",     "什么嘛，这么简单的事情，你居然专门跑来问我。", "zh", None),
    ("gpt_cn_manbo",      "曼波·中文口播",       "refs/cn_manbo.wav",        "终于吃到北京烤鸭的兄弟们", "zh", None),
    ("gpt_bili_yunxi",    "B站·云希风解说男声",   "refs/cn_male_steady.wav",  "安徽六岁女童被伤案告破女童母亲及同居男子被拘", "zh", None),
    ("gpt_wushi",         "巫师财经·解说男声",   "refs/cn_wushi.wav",        "很多脏事儿，在东南亚，执法者是会亲自下场参与这门生意的，这为后面他的布局买下了伏笔。", "zh", None),
    ("gpt_shijuju",       "诗歌剧·v4微调模型",   "refs/cn_shijuju.wav",      "有些人见了面也不知该说些什么。", "zh", 9883),
]
GPT_VOICE_MAP = {v[0]: v for v in GPT_VOICES}
GPT_MANBO_ID = "gpt_cn_manbo"


def build_tts(model_dir):
    lexicon = os.path.join(model_dir, "lexicon-us-en.txt") + "," + os.path.join(model_dir, "lexicon-zh.txt")
    if not os.path.exists(lexicon.split(",")[0]):
        lexicon = os.path.join(model_dir, "lexicon-en-us.txt") + "," + os.path.join(model_dir, "lexicon-zh.txt")
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=os.path.join(model_dir, "model.onnx"),
                voices=os.path.join(model_dir, "voices.bin"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                lexicon=lexicon,
            ),
            num_threads=2,
            provider="cpu",
        ),
        max_num_sentences=1,
    )
    if not cfg.validate():
        raise RuntimeError("模型配置校验失败，请检查模型目录: " + model_dir)
    return sherpa_onnx.OfflineTts(cfg)


class TtsApp:
    @staticmethod
    def _looks_wav(data):
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"

    @staticmethod
    def _to_mp3_bytes(data):
        """把合成音频（wav）转成 64k 单声道 mp3 字节；已是 mp3 或失败返回 None。
        用于实时合成缓存落盘前压缩：wav 约 1MB/句，mp3 约 0.1MB/句，省 90% 空间。
        全程无窗口（NO_WINDOW_FLAGS + hidden_startupinfo），不弹命令行。"""
        if not data:
            return None
        # 已经是 mp3 就不重复转
        if (data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
                or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)):
            return None
        if not TtsApp._looks_wav(data):
            return None
        ff = shutil.which("ffmpeg")
        if not ff:
            return None
        fd, tmp_in = tempfile.mkstemp(suffix=".wav")
        fd2, tmp_out = tempfile.mkstemp(suffix=".mp3")
        os.close(fd); os.close(fd2)
        try:
            with open(tmp_in, "wb") as f:
                f.write(data)
            cmd = [ff, "-y", "-loglevel", "error", "-i", tmp_in,
                   "-vn", "-ac", "1", "-ar", "24000", "-codec:a", "libmp3lame",
                   "-b:a", "64k", tmp_out]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=120, creationflags=NO_WINDOW_FLAGS,
                           startupinfo=hidden_startupinfo())
            if os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 1000:
                with open(tmp_out, "rb") as f:
                    return f.read()
            return None
        except Exception:
            return None
        finally:
            for p in (tmp_in, tmp_out):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def __init__(self, model_dir, cache_dir):
        self.model_dir = model_dir
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        # Kokoro 改成按需加载：当前音色列表里只有 GPT 角色，没必要开机就把
        # Kokoro 模型装进内存。默认参数只给健康检查用，真正合成前会按模型刷新。
        self.tts = None
        self.kokoro_lock = threading.Lock()
        self.load_seconds = 0
        self.num_speakers = len(VOICE_NAMES)
        self.sample_rate = 24000
        # 实时朗读散装 wav 缓存上限：超过就按最旧优先删，防止几天堆到几个 GB。
        # prebuilt/ 子目录是用户的预合成成果，绝对不碰。
        self._cache_max_bytes = 1.5 * 1024 * 1024 * 1024
        self._cache_last_prune = 0.0
        # 实时合成（非预合成）的当前状态，供服务管理器显示「现在在干什么」。
        # 只记录最近一句 + 累计句数，不存音频，开销可忽略。
        self.live_lock = threading.Lock()
        self.live = {
            "state": "idle", "text": "", "voice": "",
            "startedAt": 0.0, "finishedAt": 0.0,
            "lastDuration": 0.0, "totalCount": 0, "error": "",
            "doneSince": 0.0, "queued": 0,
            # 按请求 ID 精确记录每句的状态，供朗读页判定「在做/排队/已完成/失败/没接到」，
            # 不再靠超时时长去猜。reqId 由朗读页发 /tts 时带上。
            "activeReqId": "", "queuedReqIds": [],
            "doneReqIds": [], "failedReqIds": [],
            # 朗读页上报的实时合成队列（队首=正在合成，其后=排队），供服务管理器显示
            "queue": [], "queueAt": 0.0
        }
        # 实时合成串行锁：朗读天然有先后顺序，但前端会一次并行发当前句+后几句，
        # ThreadingHTTPServer 下会同时抢同一个引擎，导致后句插到当前句前面合成、
        # live 状态被后句覆盖。这里强制一句一句来，先到先合成，严格按顺序。
        self.live_synth_lock = threading.Lock()

    def prune_audio_cache(self, force=False):
        """散装 wav 超过上限时删最旧的，保留最近使用的。低频调用（每 5 分钟一次）。"""
        now = time.time()
        if not force and now - self._cache_last_prune < 300:
            return
        self._cache_last_prune = now
        try:
            # 只扫根目录散装 wav/mp3（实时合成缓存）；prebuilt 是有用成果，跳过
            items = []
            total = 0
            for name in os.listdir(self.cache_dir):
                p = os.path.join(self.cache_dir, name)
                if not os.path.isfile(p) or not name.lower().endswith((".wav", ".mp3")):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                total += st.st_size
                items.append((st.st_mtime, st.st_size, p))
            if total <= self._cache_max_bytes:
                return
            # 最旧优先删，降到上限的 70% 就停（留余量避免每次合成都触发）
            target = self._cache_max_bytes * 0.7
            items.sort()
            removed = 0
            freed = 0
            for mtime, size, p in items:
                if total - freed <= target:
                    break
                try:
                    os.remove(p)
                    freed += size
                    removed += 1
                except OSError:
                    pass
            if removed:
                log("实时音频缓存超限，清理 %d 个旧文件释放 %.1f MB" %
                    (removed, freed / (1024 * 1024)))
        except Exception as e:
            log("清理音频缓存失败: %s" % e, "WARN")

    def ensure_kokoro(self):
        """第一次用到 Kokoro 音色时才加载模型（本地 CPU 推理，不占显存）。"""
        if self.tts is not None:
            return self.tts
        with self.kokoro_lock:
            if self.tts is None:
                t0 = time.time()
                self.tts = build_tts(self.model_dir)
                self.load_seconds = round(time.time() - t0, 2)
                self.num_speakers = int(getattr(self.tts, "num_speakers", 0) or 0)
                self.sample_rate = int(self.tts.sample_rate)
                log("Kokoro 模型按需加载完成，耗时 %ss" % self.load_seconds)
        return self.tts

    def voices(self):
        result = []
        # 只保留体验较好的 51-53 号音色
        for i in KEEP_SIDS:
            if i >= self.num_speakers:
                continue
            name = VOICE_NAMES[i] if i < len(VOICE_NAMES) else "音色 %d" % (i + 1)
            result.append({"id": str(i), "name": "%s（音色 %d）" % (name, i)})
        # GPT-SoVITS 角色音色（零样本克隆 + v4 微调，统一中文模型发音）
        for cfg in GPT_VOICES:
            result.append({"id": cfg[0], "name": cfg[1] + "（本地模型）"})
        return result

    def synth(self, text, voice, rate):
        text = (text or "").strip()
        if not text:
            raise ValueError("文本为空")
        voice = str(voice)
        if voice in GPT_VOICE_MAP:
            cfg = GPT_VOICE_MAP[voice]
            # 专属端口（诗歌剧 v4）固定路由；零样本音色轮询 v2 进程池。
            fixed_port = cfg[5] if len(cfg) > 5 else None
            force_url = ("http://127.0.0.1:%d" % fixed_port) if fixed_port else None
            return self._synth_gpt(text, rate, cfg, force_url=force_url)
        self.ensure_kokoro()
        manbo = False
        if manbo:
            sid = MANBO_SID if self.num_speakers > MANBO_SID else 0
        else:
            try:
                sid = int(voice)
            except (TypeError, ValueError):
                sid = 18 if self.num_speakers > 18 else 0
        if self.num_speakers and sid >= self.num_speakers:
            sid = 0
        speed = max(0.5, min(2.0, float(rate) / 100.0))
        if manbo:
            speed = round(speed * MANBO_SPEED_RATE, 3)

        # 曼波音色单独缓存，且用较低采样率写出实现降调（浏览器按 header 播放即变低沉）
        key = hashlib.md5(("%s|%s|%s|%s" % (text, "manbo" if manbo else sid, sid, speed)).encode("utf-8")).hexdigest()
        wav_name = ("manbo_" if manbo else "") + key + ".wav"
        wav_path = os.path.join(self.cache_dir, wav_name)
        duration = None
        if not os.path.exists(wav_path):
            gen = sherpa_onnx.GenerationConfig()
            gen.sid = sid
            gen.speed = speed
            gen.silence_scale = 0.2
            audio = self.tts.generate(text, gen)
            if not audio or len(audio.samples) == 0:
                raise RuntimeError("语音生成失败")
            write_sr = int(audio.sample_rate * (MANBO_PITCH_RATE if manbo else 1.0))
            sf.write(wav_path, audio.samples, samplerate=write_sr, subtype="PCM_16")
            duration = round(len(audio.samples) / write_sr, 3)
        with open(wav_path, "rb") as f:
            data = f.read()
        if duration is None:
            try:
                info = sf.info(wav_path)
                duration = round(info.duration, 3)
            except Exception:
                duration = None
        return wav_name, data, duration, "audio/wav"

    def _synth_gpt(self, text, rate, voice_cfg, force_url=None):
        """GPT-SoVITS 零样本音色：按音色带参考音频参数调用本地整合包 API。
        每个请求自带 ref，音色之间互不干扰，也无需 change_refer 全局切换。
        voice_cfg = (id, 显示名, 参考音频相对路径, 参考文本, 参考语言)
        """
        import io
        import urllib.parse
        import urllib.request
        # 只加载当前音色需要的那套模型：零样本音色走 v2(9880)，诗歌剧 v4 走 9883。
        # 模型首次加载约 20 秒，这里等待就绪而不是直接回退系统语音。
        target_port = (int(force_url.rsplit(":", 1)[1]) if force_url
                       else (GPT_MANBO_PORTS[0] if GPT_MANBO_PORTS else 9880))
        ensure_gpt_sovits(wait_seconds=75, port=target_port)
        vid, vname, ref_rel, prompt, prompt_lang = voice_cfg[:5]
        try:
            speed = max(0.5, min(2.0, float(rate) / 100.0))
        except (TypeError, ValueError):
            speed = 1.0
        key = hashlib.md5(("%s|%s|%s" % (vid, text, speed)).encode("utf-8")).hexdigest()
        base = "gpt_" + key
        cached = None
        for ext in (".wav", ".mp3"):
            p = os.path.join(self.cache_dir, base + ext)
            if os.path.exists(p):
                cached = (p, ext)
                break
        if cached:
            wav_path, ext = cached
            with open(wav_path, "rb") as f:
                data = f.read()
        else:
            # 参考音频路径：优先用整合包工作目录下的相对路径；
            # 若本地 tts/refs 存在同名文件则改用绝对路径，兼容独立部署。
            ref = ref_rel
            local_ref = os.path.join(HERE, "refs", os.path.basename(ref_rel))
            if os.path.exists(local_ref):
                ref = local_ref
            params = {
                "text": text, "text_language": "zh", "speed": speed,
                "refer_wav_path": ref,
                "prompt_text": prompt,
                "prompt_language": prompt_lang,
            }
            log("GPT音色[%s] 请求 ref=%s" % (vname, os.path.basename(ref)), "INFO")
            # 轮询把并发请求分到不同推理进程；某个进程没起来/失败时自动回退到下一个
            if force_url:
                candidates = [force_url]
            else:
                # 只轮询当前真正在监听的推理进程：显存只够起 2 个时，第三个端口
                # 不存在，每次轮到它都要先失败一次再回退，拖慢并发。
                alive = [u for u in GPT_MANBO_URLS if _port_listening(
                    int(u.rsplit(":", 1)[1]) if u.rsplit(":", 1)[-1].isdigit() else 0
                )] or list(GPT_MANBO_URLS)
                start = next(_gpt_rr) % len(alive)
                candidates = [alive[(start + k) % len(alive)] for k in range(len(alive))]
            errors = []
            data = None
            for ci, base_url in enumerate(candidates):
                # 注意：不要复用 base 变量，它是上面的音频缓存文件名前缀
                # 方式一：GET 接口带 ref 参数（整合包 api.py 支持，按请求隔离）
                url = base_url + "/?" + urllib.parse.urlencode(params)
                try:
                    # 单句推理超时：模型就绪后正常几秒，20 秒足够；过长会让引擎
                    # 偶发挂住的句把 live_synth_lock 握死，后面全堵。
                    # 模型冷启动的等待在 ensure_gpt_sovits(wait_seconds=75) 里已完成。
                    with urllib.request.urlopen(url, timeout=20) as resp:
                        data = resp.read()
                except Exception as e:
                    errors.append(base_url + " GET: " + str(e))
                # 方式二：标准 /tts_json 接口（备用，兼容其他整合包版本）
                if not data:
                    payload = {
                        "text": text, "text_lang": "zh",
                        "ref_audio_path": ref, "prompt_text": prompt, "prompt_lang": prompt_lang,
                        "top_k": 5, "top_p": 1, "temperature": 1,
                        "text_split_method": "cut5", "batch_size": 1,
                        "speed_factor": speed, "streaming_mode": False, "media_type": "wav"
                    }
                    req = urllib.request.Request(
                        base_url + "/tts_json",
                        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        headers={"Content-Type": "application/json"}
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=20) as resp:
                            data = resp.read()
                    except Exception as e:
                        errors.append(base_url + " POST: " + str(e))
                if data:
                    if ci:
                        log("GPT音色[%s] 主进程不可用，已切到 %s" % (vname, base_url), "INFO")
                    break
            if not data:
                raise RuntimeError("GPT-SoVITS 模型未就绪或音色[%s]调用失败（%s）。语音引擎正在按需加载，请稍候重试：%s" %
                                   (vname, "；".join(GPT_MANBO_URLS), "；".join(errors)))
            # 有些版本 /tts_json 返回 JSON（audio 为 base64），统一解成音频字节
            if data[:1] in (b"{", b"["):
                try:
                    obj = json.loads(data.decode("utf-8"))
                    encoded = obj.get("audio") or obj.get("data") or ""
                    if encoded:
                        data = base64.b64decode(str(encoded).split(",")[-1])
                except Exception:
                    pass
            # 不能用 len(data) < 100 粗暴判空：GPT-SoVITS 对极短句/静音段会返回
            # 只有 WAV 头+少量采样点的合法音频（如 b'RIFF$...WAVEfmt...'），
            # 字节数不足 100 就被误判成空音频、整句降级成系统语音。
            # 改为按音频格式头判断：有 RIFF/WAVE 或 MP3 帧头即为有效音频，
            # 只有真正空响应或错误文本（连音频头都没有）才报错。
            is_audio = (
                self._looks_wav(data)
                or data[:3] == b"ID3"
                or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
                or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)
            )
            if not is_audio:
                raise RuntimeError("GPT-SoVITS 返回了空音频：" + str(data[:200]))
            ext = ".mp3" if (data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")) else ".wav"
            # 实时合成缓存统一压缩成 64k mp3 落盘（体积约 wav 的 1/12）。
            # 转码失败就退回原 wav，绝不影响出声；前端按返回的 mime 播放。
            if ext == ".wav":
                mp3 = self._to_mp3_bytes(data)
                if mp3:
                    data = mp3
                    ext = ".mp3"
            wav_path = os.path.join(self.cache_dir, base + ext)
            with open(wav_path, "wb") as f:
                f.write(data)
        mime = "audio/mpeg" if ext == ".mp3" else "audio/wav"
        duration = None
        try:
            duration = round(sf.info(io.BytesIO(data)).duration, 3)
        except Exception:
            pass
        return os.path.basename(wav_path), data, duration, mime


class PrebuiltManager:
    """整本书预合成：批量调用 synth 生成 MP3，落盘 + manifest，供桌面/安卓端直接播放。

    新目录结构： cache/prebuilt/<书名>/<音色>/<章节标题>/第0001句_<hash>.mp3
    旧目录结构（继续兼容）： cache/prebuilt/<bookHash>/<manifest.json + <hash>.mp3>
    文件名末尾保留句子 hash，前端按清单里的原文定位，文件名只方便人工查看。
    manifest.json: {bookId, bookName, voice, rate, createdAt, total, done, chapters, entries:{hash:{duration,size,text,file,order,chapter,chapterTitle}}}
    """
    def __init__(self, app, root):
        self.app = app
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.jobs = {}          # key -> {state,total,done,errors,startedAt,finishedAt,...}
        self.lock = threading.Lock()
        # /prebuilt/list 的扫描缓存：全盘 os.walk + 逐文件 getsize/sniff_format 很慢
        # （实测 900ms / 200KB），而进朗读面板/轮询会连调几次。用 manifest 目录
        # 签名命中复用，预合成写入或删书时签名变化自动失效，另有 2 秒 TTL 兜底。
        self._list_cache = None
        self._list_cache_lock = threading.Lock()
        # hash→音频路径索引：整本书提交时若每句都递归 os.walk 找音频，
        # 新句（清单里没有）会各扫一遍全盘，8789 句就是上亿次文件比对，
        # 卡在「预合成开始」之前，任务永远 running/done=0，用户点什么都没反应。
        # 改为启动时一次扫描建索引，之后按 hash O(1) 命中。
        self._hash_index = None
        self._hash_index_lock = threading.Lock()
        # /prebuilt/status 的磁盘统计缓存：进朗读面板会每秒轮询，而统计要遍历
        # 上万条清单逐条 stat，1.4 秒/次会把页面拖死（还在锁内，堵住其它请求）。
        # 缓存 2 秒；进度数字(done/pending/currentText)仍实时，只缓存磁盘口径。
        self._status_stat_cache = {}
        self._status_stat_lock = threading.Lock()
        # GPT-SoVITS 推理吃显存，但 3090(24G) 单路仅占约 7G。
        # 默认 4 路并行把 GPU 吃满（实测 2 路时利用率仅 ~28%、风扇不转），
        # 最多 6 路，前端仍可手动下调；小显存卡选 1~2 路即可。
        self.default_workers = 4
        self.max_workers = 6

    @staticmethod
    def text_hash(text):
        return hashlib.md5((text or "").strip().encode("utf-8")).hexdigest()

    # ---- 简繁双口径命中：旧清单多是简体原文算的 hash，新提交用繁体原文，
    # 单看一个口径会让「已合成」的句子被判成待做、排到队头重复合成。 ----
    _simp_dict = None
    _simp_dict_loaded = False

    @classmethod
    def _load_simp_dict(cls):
        if cls._simp_dict_loaded:
            return cls._simp_dict
        cls._simp_dict_loaded = True
        d = {}
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            # 运行版在 dist/windows/tts，源码版在 tts/，都向上找 reader/js/zhconv.js
            for base in (here, os.path.dirname(here), os.path.dirname(os.path.dirname(here))):
                p = os.path.join(base, "reader", "js", "zhconv.js")
                if os.path.exists(p):
                    with open(p, "r", encoding="utf-8") as f:
                        m = re.search(r"const DICT = (\{.*?\});", f.read(), re.S)
                    if m:
                        d = json.loads(m.group(1))
                    break
        except Exception:
            d = {}
        cls._simp_dict = d
        return d

    @classmethod
    def to_simplified(cls, text):
        d = cls._load_simp_dict()
        if not d:
            return str(text or "")
        s = str(text or "")
        out, i = [], 0
        while i < len(s):
            matched = False
            for L in range(min(6, len(s) - i), 0, -1):
                v = d.get(s[i:i + L])
                if v:
                    out.append(v); i += L; matched = True; break
            if not matched:
                out.append(s[i]); i += 1
        return "".join(out)

    @classmethod
    def text_hashes(cls, text):
        """返回文本的原文 hash + 简体 hash 两个口径（去重）。"""
        out = [cls.text_hash(text)]
        hs = cls.text_hash(cls.to_simplified(text))
        if hs not in out:
            out.append(hs)
        return out

    def book_dir(self, book_id, voice):
        key = hashlib.md5(("%s|%s" % (book_id or "", voice or "")).encode("utf-8")).hexdigest()[:16]
        return os.path.join(self.root, key), key

    def status_key(self, book_id, voice):
        return hashlib.md5(("%s|%s" % (book_id or "", voice or "")).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def safe_name(value, fallback):
        """把书名/章节名/音色变成 Windows + Android 都安全的文件夹名。"""
        s = str(value or "").strip()
        s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)
        s = re.sub(r"\s+", " ", s).strip(" .")
        if not s:
            s = str(fallback or "untitled").strip() or "untitled"
        return s[:80]

    def legacy_dir(self, book_id, voice):
        key = self.status_key(book_id, voice)
        return os.path.join(self.root, key), key

    def _index_path(self):
        return os.path.join(self.root, "index.json")

    def _load_index(self):
        try:
            with open(self._index_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_json(self, path, data):
        tmp = "%s.tmp.%d" % (path, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def _save_index(self, key, rel):
        idx = self._load_index()
        if idx.get(key) == rel:
            return
        idx[key] = rel
        self._write_json(self._index_path(), idx)

    def _scan_book_dir(self, book_id, voice):
        """兼容旧目录与手工移动：在 root 下找 manifest.json 匹配的目录。"""
        key = self.status_key(book_id, voice)
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames.sort()
            if "manifest.json" not in filenames:
                continue
            path = os.path.join(dirpath, "manifest.json")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    m = json.load(f)
            except Exception:
                continue
            if (str(m.get("bookId") or "") == str(book_id or "") and
                    str(m.get("voice") or "") == str(voice or "")):
                rel = os.path.relpath(dirpath, self.root)
                self._save_index(key, rel)
                return dirpath, key
        return None, key

    def book_dir(self, book_id, voice, book_name=None):
        """新任务落盘到 书名/音色/ 目录；旧任务通过 index 或扫描继续可用。"""
        key = self.status_key(book_id, voice)
        idx = self._load_index().get(key)
        if idx and not os.path.isabs(idx):
            candidate = os.path.normpath(os.path.join(self.root, idx))
            if os.path.isdir(candidate):
                return candidate, key
        found, key = self._scan_book_dir(book_id, voice)
        if found:
            return found, key
        if book_name:
            rel = os.path.join(
                self.safe_name(book_name, book_id or "book"),
                self.safe_name(voice or "", "voice")
            )
            path = os.path.join(self.root, rel)
            os.makedirs(path, exist_ok=True)
            self._save_index(key, rel.replace("\\", "/"))
            return path, key
        return self.legacy_dir(book_id, voice)

    def manifest_path(self, book_id, voice, book_name=None):
        d, _ = self.book_dir(book_id, voice, book_name)
        return os.path.join(d, "manifest.json")

    def load_manifest(self, book_id, voice):
        path = self.manifest_path(book_id, voice)
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    @staticmethod
    def sniff_format(data_or_path):
        """按魔数识别真实音频格式，不信任易变的扩展名。

        传入 bytes 或文件路径都可以。返回 wav/mp3/ogg/flac/bin。
        ffmpeg 失败时曾把原始音频写成 .bin，浏览器/WebView 认不出；
        列表统计和取音频都按魔数判断，就能把这类文件也正常显示和播放。
        """
        try:
            if isinstance(data_or_path, (bytes, bytearray)):
                head = bytes(data_or_path[:16])
            else:
                with open(data_or_path, "rb") as f:
                    head = f.read(16)
        except Exception:
            head = b""
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "wav"
        if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            return "mp3"
        if head[:4] == b"OggS":
            return "ogg"
        if head[:4] == b"fLaC":
            return "flac"
        if not isinstance(data_or_path, (bytes, bytearray)):
            low = str(data_or_path).lower()
            for ext, fmt in ((".wav", "wav"), (".mp3", "mp3"), (".ogg", "ogg"), (".flac", "flac")):
                if low.endswith(ext):
                    return fmt
        return "bin"

    @staticmethod
    def mime_for_format(fmt):
        return {
            "wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg",
            "flac": "audio/flac"
        }.get(fmt, "application/octet-stream")

    @staticmethod
    def _name_has_hash(name, h):
        """文件名是否含完整 hash：兼容纯 <hash>.mp3 与真实书的 第N句_<hash>.mp3。"""
        if not h:
            return False
        base = os.path.splitext(name)[0]
        return (base == h or base.startswith(h + ".") or
                base.endswith("_" + h) or base.endswith("-" + h))

    def _build_hash_index(self):
        """一次扫描 prebuilt 根，建立 hash → 真实文件路径。任务/查询共用，避免逐句全盘找。"""
        with self._hash_index_lock:
            if self._hash_index is not None:
                return self._hash_index
            idx = {}
            for dirpath, _dirs, files in os.walk(self.root):
                for name in files:
                    stem = os.path.splitext(name)[0]
                    # 文件名形如 第0298句_<hash>.mp3 或 <hash>.mp3
                    for h in (stem.rsplit("_", 1)[-1], stem.rsplit("-", 1)[-1], stem):
                        if len(h) == 32 and h not in idx:
                            idx[h] = os.path.join(dirpath, name)
                            break
            self._hash_index = idx
            return idx

    def invalidate_hash_index(self):
        """写入/删除音频后调用，让下一次查找重建索引。"""
        with self._hash_index_lock:
            self._hash_index = None

    def find_audio_by_hash(self, h):
        """书 ID / 音色对不上时按 hash 全局兜底，避免旧音频明明在却取不到。"""
        if not h:
            return None
        fp = self._build_hash_index().get(str(h).lower())
        return fp if fp and os.path.exists(fp) else None

    @staticmethod
    def _entry_file_path(folder, entry, h, index=None):
        """清单里记录的是相对路径；兼容早期只放 <hash>.mp3 的旧目录。"""
        rel = str((entry or {}).get("file") or (h + ".mp3")).replace("\\", "/")
        parts = [p for p in rel.split("/") if p and p not in (".", "..")]
        path = os.path.join(folder, *parts)
        if os.path.exists(path):
            return path
        legacy = os.path.join(folder, h + ".mp3")
        if os.path.exists(legacy):
            return legacy
        if not h:
            return None
        # 音频被手工挪到章节子目录时，按 hash 找一次。优先用预建索引，
        # 只有调用方没传索引（冷启动查询）才退回递归扫描。
        if index is not None:
            fp = index.get(str(h).lower())
            return fp if fp and os.path.exists(fp) else None
        for dirpath, _dirs, files in os.walk(folder):
            for name in files:
                base = os.path.splitext(name)[0]
                if (base == h or base.startswith(h + ".") or
                        base.endswith("_" + h) or base.endswith("-" + h)):
                    return os.path.join(dirpath, name)
        return None

    def own_audio_hashes(self, book_id, voice, book_name=None):
        """当前音色目录里已有「真实音频」的 hash 集合，供覆盖续合/补做共用。

        只看「是不是自己」：别的音色有不算，语速变没变也不看——只要当前音色
        目录里这句有 >1000 字节的音频文件，就认定已合成，覆盖时直接跳过。
        """
        out = set()
        try:
            d, _ = self.book_dir(book_id, voice, book_name)
            mf = os.path.join(d, "manifest.json")
            entries = {}
            if os.path.exists(mf):
                with open(mf, "r", encoding="utf-8") as f:
                    entries = (json.load(f).get("entries") or {})
            for h, e in entries.items():
                fp = self._entry_file_path(d, e, h)
                if fp and os.path.getsize(fp) > 1000:
                    out.add(h)
        except Exception:
            pass
        return out

    def _list_signature(self):
        """list_books 缓存签名：manifest 文件 + 音频目录的结构指纹。

        预合成会不断往章节目录写音频并重写 manifest；删除书籍会删目录。
        这些操作都会改变 manifest 的 mtime 或目录集合，签名随之变化，缓存自动失效。
        os.walk 只读目录项、stat 只取元数据，不打开音频文件，远快于逐句 sniff_format。
        """
        sig = []
        try:
            for folder, dirs, files in os.walk(self.root):
                dirs.sort()
                # 章节目录的 mtime 覆盖音频新增/删除（manifest 可能晚于音频写入）
                dstat = None
                try:
                    ds = os.stat(folder)
                    dstat = (ds.st_mtime_ns, len(files))
                except OSError:
                    pass
                sig.append((os.path.relpath(folder, self.root), dstat))
                if "manifest.json" in files:
                    p = os.path.join(folder, "manifest.json")
                    try:
                        st = os.stat(p)
                        sig.append(("manifest", os.path.relpath(p, self.root),
                                    st.st_mtime_ns, st.st_size))
                    except OSError:
                        pass
        except Exception:
            pass
        return tuple(sig)

    def list_books(self):
        """列出所有已预合成的书，附带手机增量下载所需的 hash 集合/容量/更新时间。"""
        now = time.time()
        sig = self._list_signature()
        with self._list_cache_lock:
            if (self._list_cache and self._list_cache[0] == sig
                    and now - self._list_cache[1] < 2.0):
                return self._list_cache[2]
        result = []
        try:
            # 一次建好 hash→路径索引，下面逐句只做字典查找；否则每句 _entry_file_path
            # 都递归扫目录，大败局 1.1 万句 = 5.8 秒，手机首次进朗读页就卡在这一步。
            list_idx = self._build_hash_index()
            # 新布局是 书名/音色/章节/第N句.mp3，manifest 可能嵌套两层，递归找。
            for folder, _dirs, files in os.walk(self.root):
                if "manifest.json" not in files:
                    continue
                path = os.path.join(folder, "manifest.json")
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        m = json.load(f)
                except Exception:
                    continue
                entries = m.get("entries", {}) or {}
                # 只算磁盘上确实存在且非空的音频，避免清单残留导致手机反复下不到。
                # 必须按 entry.file 找，不能只认 <hash>.mp3，否则嵌套目录会被漏掉。
                hashes, total_bytes = [], 0
                formats = {}
                for h, e in entries.items():
                    fp = self._entry_file_path(folder, e, h, list_idx)
                    if not fp:
                        continue
                    size = os.path.getsize(fp)
                    if size <= 100:
                        continue
                    hashes.append(h)
                    total_bytes += size
                    # 按魔数统计真实格式（mp3 可能被回退写成 .bin/.wav）
                    fmt = self.sniff_format(fp)
                    formats[fmt] = formats.get(fmt, 0) + 1
                result.append({
                    "bookId": m.get("bookId"), "bookName": m.get("bookName"),
                    "voice": m.get("voice"), "total": m.get("total", 0),
                    "done": len(hashes), "createdAt": m.get("createdAt", 0),
                    "updatedAt": m.get("updatedAt", 0) or m.get("createdAt", 0),
                    "bytes": total_bytes, "hashes": hashes,
                    "entryCount": len(entries), "missing": max(0, len(entries) - len(hashes)),
                    "formats": formats, "rate": m.get("rate", 100),
                    "chapters": m.get("chapters", [])
                })
        except Exception:
            pass
        with self._list_cache_lock:
            self._list_cache = (sig, now, result)
        return result

    def delete_book(self, book_id, voice=""):
        """删除某本书在电脑上的全部预合成目录、清单和索引。

        书可能按音色拆成多个目录，也可能位于旧版 hash 目录；统一按 manifest
        里的 bookId 扫描，不信任请求方传来的文件名。删除书籍时调用它，避免
        书删了但音频长期占用显存目录/磁盘。
        """
        book_id = str(book_id or "")
        voice = str(voice or "")
        if not book_id:
            return {"ok": False, "error": "缺少 bookId"}
        root_abs = os.path.abspath(self.root)

        def under_root(path):
            p = os.path.abspath(path)
            try:
                same = os.path.commonpath([root_abs, p]) == root_abs
            except ValueError:
                same = False
            return same and p != root_abs

        targets = []
        seen = set()
        keys = set()
        for folder, _dirs, files in os.walk(root_abs):
            if "manifest.json" not in files:
                continue
            manifest_path = os.path.join(folder, "manifest.json")
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    m = json.load(f)
            except Exception:
                continue
            if not isinstance(m, dict) or str(m.get("bookId") or "") != book_id:
                continue
            mv = str(m.get("voice") or "")
            if voice and mv != voice:
                continue
            norm = os.path.normcase(os.path.normpath(folder))
            if norm in seen:
                continue
            seen.add(norm)
            targets.append((folder, mv))
            keys.add(self.status_key(book_id, mv))

        # 清单损坏或不存在时，按 index 里的精确音色兜底一次。
        if voice:
            key = self.status_key(book_id, voice)
            idx = self._load_index()
            rel = idx.get(key)
            if rel and not os.path.isabs(rel):
                candidate = os.path.normpath(os.path.join(root_abs, rel))
                norm = os.path.normcase(candidate)
                if under_root(candidate) and os.path.isdir(candidate) and norm not in seen:
                    seen.add(norm)
                    targets.append((candidate, voice))
                    keys.add(key)

        with self.lock:
            for key in keys:
                job = self.jobs.get(key)
                if job and job.get("state") in ("running", "cancelling"):
                    job["state"] = "cancelled"
                    job["finishedAt"] = time.time()
                    job["lastSeen"] = 0

        deleted = 0
        total_bytes = 0
        voices = []
        errors = []
        removed_dirs = []
        for folder, mv in targets:
            if not under_root(folder):
                continue
            try:
                for dirpath, _dirs, files in os.walk(folder):
                    for name in files:
                        try:
                            total_bytes += os.path.getsize(os.path.join(dirpath, name))
                        except OSError:
                            pass
                shutil.rmtree(folder)
                deleted += 1
                removed_dirs.append(folder)
                if mv and mv not in voices:
                    voices.append(mv)
            except Exception as e:
                errors.append(str(e))

        # 清掉索引；顺便丢弃指向已删目录的残留项。
        idx = self._load_index()
        changed = False
        for key in keys:
            if key in idx:
                idx.pop(key, None)
                changed = True
        for key, rel in list(idx.items()):
            if rel and not os.path.isabs(rel):
                candidate = os.path.normpath(os.path.join(root_abs, rel))
                if not os.path.isdir(candidate):
                    idx.pop(key, None)
                    changed = True
        if changed:
            self._write_json(self._index_path(), idx)

        # 书名目录空了就一并删掉，避免留一堆空壳目录。
        for parent in sorted({os.path.dirname(d) for d in removed_dirs}, key=lambda p: p.count(os.sep), reverse=True):
            if not under_root(parent):
                continue
            try:
                if not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass

        self.invalidate_hash_index()
        return {"ok": not errors, "deleted": deleted, "bytes": total_bytes,
                "voices": voices, "errors": errors}

    def _disk_stat(self, book_id, voice, manifest, idx):
        """磁盘真实已合成数/字节，按书+音色缓存 2 秒。用预建索引避免逐句递归扫描。"""
        ck = (book_id, voice)
        now = time.time()
        with self._status_stat_lock:
            hit = self._status_stat_cache.get(ck)
            if hit and now - hit[0] < 2:
                return hit[1]
        d, _ = self.book_dir(book_id, voice)
        saved = 0
        saved_bytes = 0
        for h, e in (manifest.get("entries") or {}).items():
            fp = self._entry_file_path(d, e or {}, h, idx)
            if fp:
                try:
                    sz = os.path.getsize(fp)
                    if sz > 100:
                        saved += 1
                        saved_bytes += sz
                except OSError:
                    pass
        val = (saved, saved_bytes)
        with self._status_stat_lock:
            self._status_stat_cache[ck] = (now, val)
        return val

    def status(self, book_id, voice):
        key = self.status_key(book_id, voice)
        # 索引只建一次（约 40ms），所有查找共用；必须在拿 self.lock 之前建，
        # 否则建索引期间的 os.walk 会把其它请求一起堵在锁外。
        idx = self._build_hash_index()
        with self.lock:
            job = self.jobs.get(key)
            if job:
                # 前端仍在轮询 = 页面还开着；用于看门狗判断“关闭浏览器”。
                job["lastSeen"] = time.time()
                # 只输出前端要用的字段：queue 是可追加的 deque、集合也不能 JSON 序列化，
                # 直接 dict(job) 会让 HTTP 响应用 json.dumps 失败，进度就一直刷不出来。
                result = {k: v for k, v in job.items()
                          if k not in ("queue", "enqueuedHashes", "allHashes", "extraChapters")}
                # 取消/失败时也告诉前端磁盘上真实存了多少句，
                # 避免只报本次任务的 done/total 让人误以为已合成的音频全丢了。
                try:
                    m = self.load_manifest(book_id, voice) or {}
                    saved, saved_bytes = self._disk_stat(book_id, voice, m, idx)
                    result["savedCount"] = saved
                    result["savedBytes"] = saved_bytes
                except Exception:
                    pass
                return result
        manifest = self.load_manifest(book_id, voice)
        if manifest:
            # 空闲/完成态轮询也走缓存：大败局 2 万条 splitHashes 逐条 stat 要 0.6 秒，
            # 页面每秒刷两次就卡。缓存 2 秒，期间磁盘统计不变（写入由任务分支处理）。
            ck = (book_id, voice, "manifest")
            now = time.time()
            with self._status_stat_lock:
                hit = self._status_stat_cache.get(ck)
                if hit and now - hit[0] < 2:
                    return hit[1]
            def finish(res):
                with self._status_stat_lock:
                    self._status_stat_cache[ck] = (now, res)
                return res

            # 统计口径统一到「当前分句」：splitHashes 是最近一次提交的全书句子 hash，
            # 只要其中任一音色磁盘上有真实音频就算已合成；绝不拿累积的 entries 数当分子。
            split_total = int(manifest.get("splitTotal") or 0)
            split_hashes = manifest.get("splitHashes") or []
            if split_total or split_hashes:
                entries = manifest.get("entries") or {}
                d0, _ = self.book_dir(book_id, voice)
                # splitHashes 只在任务正常跑完时写；中断过的老清单有 splitTotal 却没有它，
                # 直接数会得 0，用户以为一条都没合成。此时按磁盘真实音频数兜底。
                if not split_hashes:
                    real, _ = self._disk_stat(book_id, voice, manifest, idx)
                    return finish({
                        "state": "done", "total": split_total,
                        "done": min(real, split_total), "errors": 0,
                        "bookName": manifest.get("bookName"), "voice": manifest.get("voice")
                    })
                covered = 0
                for h in split_hashes:
                    fp = self._entry_file_path(d0, entries.get(h) or {}, h, idx)
                    if not fp:
                        fp = idx.get(str(h).lower())  # 其它音色已有也算（索引直查）
                    if fp:
                        try:
                            if os.path.getsize(fp) > 100:
                                covered += 1
                        except OSError:
                            pass
                return finish({
                    "state": "done", "total": split_total or len(split_hashes),
                    "done": min(covered, split_total or len(split_hashes)), "errors": 0,
                    "bookName": manifest.get("bookName"), "voice": manifest.get("voice")
                })
            # 旧 manifest 没有 splitTotal：退回当前音色磁盘真实条目数，封顶到 total，
            # 避免分子超分母（历史分句残留仍可能让数字偏大，但不会再出现 1767/702）。
            real, _ = self._disk_stat(book_id, voice, manifest, idx)
            total = int(manifest.get("total") or 0)
            return finish({
                "state": "done", "total": total,
                "done": min(real, total) if total else real, "errors": 0,
                "bookName": manifest.get("bookName"), "voice": manifest.get("voice")
            })
        return {"state": "idle", "total": 0, "done": 0, "errors": 0}

    def start(self, payload):
        book_id = str(payload.get("bookId", ""))
        book_name = str(payload.get("bookName", "") or book_id)
        voice = str(payload.get("voice", "") or GPT_MANBO_ID)
        rate = int(payload.get("rate", 100) or 100)
        # 默认永远走增量续跑：已经有音频的句子直接复用，不因为改了语速就整本重做。
        # 新句按当前语速合成，旧句保留原语速（条目里带自己的 rate）；确需重做时才由
        # 调用方显式传 force=true，或直接用"删除预合成"清掉后重建。
        force = bool(payload.get("force"))
        try:
            workers = int(payload.get("workers", self.default_workers) or self.default_workers)
        except (TypeError, ValueError):
            workers = self.default_workers
        workers = max(1, min(self.max_workers, workers))
        # 手机远程下达的任务：手机可能锁屏/切后台，不能因为没人轮询就被看门狗取消。
        # 这类任务只在用户显式点「取消」时才停，电脑独立跑完，手机回来再自动下载。
        persist = bool(payload.get("persist", False))
        # 用户临时点了某一章的预合成时，若书上已有整本任务在跑，新的句子要插队，
        # 否则这一章会被排到整本书队列末尾，用户会以为"点了没反应/只做了一小段"。
        priority = bool(payload.get("priority", False))
        units = payload.get("units") or []
        # 兼容纯文本数组与 {text,chapter,chapterTitle} 对象数组。
        # 章节信息写进 manifest，手机端下载时可直接看出哪些章节已有音频。
        texts = []
        chapter_of = []          # 与 texts 一一对应：(章索引, 章标题)
        chapter_map = {}
        for u in units:
            if isinstance(u, dict):
                t = str(u.get("text") or "").strip()
                ch = u.get("chapter")
                cht = str(u.get("chapterTitle") or "").strip()
            else:
                t = str(u or "").strip()
                ch = None
                cht = ""
            if not t:
                continue
            if ch is not None:
                try:
                    ch = int(ch)
                except (TypeError, ValueError):
                    ch = None
            texts.append(t)
            chapter_of.append((ch, cht))
            if ch is not None:
                info = chapter_map.setdefault(ch, {"index": ch, "title": cht, "total": 0})
                info["total"] += 1
                if cht and not info.get("title"):
                    info["title"] = cht
        chapters = [chapter_map[k] for k in sorted(chapter_map)]
        if not texts:
            raise ValueError("没有可预合成的句子")
        # 已真实合成的句数（决定进度条起点和「复用 X 句」提示）：
        # - 补做模式：按「任意音色」统计，换音色时跨音色复用，朗读本来就跨音色命中；
        # - 覆盖模式(force=true)：只按「当前音色自己」统计——覆盖到中途断了再点，
        #   只补自己还没有的句子，已用自己的音色合成过的直接跳过，不因语速变化重做。
        reused = 0
        try:
            if force:
                done_hashes = self.own_audio_hashes(book_id, voice, book_name)
            else:
                merged = self.merged_manifest(book_id, voice)
                done_hashes = set((merged.get("entries") or {}).keys())
            # 简繁双口径：旧清单的 key 可能是简体 hash，新提交是繁体原文，
            # 单口径会漏判，导致已合成的句子被排到队头重复做。
            reused = sum(1 for t in texts
                         if any(h in done_hashes for h in self.text_hashes(t)))
        except Exception:
            reused = 0
        pending = max(0, len(texts) - reused)
        key = self.status_key(book_id, voice)
        with self.lock:
            cur = self.jobs.get(key)
            if cur and cur.get("state") == "running":
                # 运行中再次提交：把新勾选的句子追加进正在消费的队列，而不是整个拒绝。
                # 这样用户可以边合成边补选章节，不必等当前任务跑完再点一次。
                q = cur.get("queue")
                if q is None:
                    return {"started": False, "reason": "already running", "state": "running",
                            "total": cur.get("total", 0), "done": cur.get("done", 0)}
                enq = cur.setdefault("enqueuedHashes", set())
                done_hashes = set()
                try:
                    if force:
                        # 覆盖模式：只看当前音色自己已有的音频，跳过、不重复覆盖
                        done_hashes = self.own_audio_hashes(book_id, voice, book_name)
                    else:
                        merged = self.merged_manifest(book_id, voice)
                        done_hashes = set((merged.get("entries") or {}).keys())
                except Exception:
                    done_hashes = set()
                added = 0
                added_hashes = []
                added_items = []
                for i, text in enumerate(texts):
                    h = self.text_hash(text)
                    hashes = self.text_hashes(text)
                    if any(x in enq for x in hashes) or any(x in done_hashes for x in hashes):
                        continue
                    enq.add(h)
                    added_hashes.append(h)
                    ch, cht = chapter_of[i] if i < len(chapter_of) else (None, "")
                    chapter_name = self.safe_name(
                        cht or (("第%02d章" % (ch + 1)) if ch is not None else ""), "未分章节"
                    )
                    rel = os.path.join(chapter_name, "第%04d句_%s.mp3" % (i + 1, h)).replace("\\", "/")
                    added_items.append((i, text, h, ch, cht, rel))
                    added += 1
                if added:
                    # 新勾选的章节优先：放在队首，当前正在合成的几句跑完后立刻接着做。
                    # extendleft 会翻转顺序，这里先 reverse 一次保持原文顺序。
                    if priority:
                        q.extendleft(reversed(added_items))
                    else:
                        q.extend(added_items)
                    cur["total"] = cur.get("total", 0) + added
                    cur["pending"] = cur.get("pending", 0) + added
                    cur.setdefault("allHashes", []).extend(added_hashes)
                    cur["priority"] = bool(cur.get("priority")) or priority
                    if chapters:
                        cur.setdefault("extraChapters", []).extend(chapters)
                return {"started": False, "reason": "appended" if added else "already running",
                        "appended": added, "priority": bool(priority and added), "state": "running",
                        "total": cur.get("total", 0), "done": cur.get("done", 0)}
            self.jobs[key] = {
                "state": "running", "bookId": book_id, "bookName": book_name,
                "voice": voice, "total": len(texts), "done": 0, "errors": 0,
                "reused": reused, "pending": pending,
                "workers": workers, "persist": persist,
                "startedAt": time.time(), "lastSeen": time.time(), "finishedAt": 0,
                "lastError": "", "currentText": "", "currentHash": ""
            }
        t = threading.Thread(target=self._run,
                             args=(key, book_id, book_name, voice, rate, texts, workers, chapters, chapter_of, force),
                             daemon=True)
        t.start()
        return {"started": True, "state": "running", "total": len(texts), "done": 0,
                "reused": reused, "pending": pending, "workers": workers}

    def _run(self, key, book_id, book_name, voice, rate, texts, workers=2, chapters=None, chapter_of=None, force=False):
        chapters = chapters or []
        chapter_of = chapter_of or []
        d, dirkey = self.book_dir(book_id, voice, book_name)
        os.makedirs(d, exist_ok=True)
        manifest_path = os.path.join(d, "manifest.json")
        manifest = None
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
            except Exception:
                manifest = None
        if not manifest:
            manifest = {"bookId": book_id, "bookName": book_name, "voice": voice,
                        "rate": rate, "createdAt": time.time(), "total": len(texts), "entries": {}}

        def merge_extra_chapters(locked=False):
            """运行中追加的章节也要写进清单，否则章节页看不到新做的内容。"""
            try:
                if locked:
                    extras = list((self.jobs.get(key) or {}).get("extraChapters") or [])
                else:
                    with self.lock:
                        extras = list((self.jobs.get(key) or {}).get("extraChapters") or [])
                if not extras:
                    return
                by_index = {}
                for c in (manifest.get("chapters") or []):
                    if isinstance(c, dict) and c.get("index") is not None:
                        by_index[int(c.get("index"))] = dict(c)
                for c in extras:
                    if not isinstance(c, dict) or c.get("index") is None:
                        continue
                    idx = int(c.get("index"))
                    cur = by_index.setdefault(idx, {"index": idx, "title": "", "total": 0})
                    if c.get("title") and not cur.get("title"):
                        cur["title"] = str(c.get("title"))
                    cur["total"] = max(int(cur.get("total") or 0), int(c.get("total") or 0))
                manifest["chapters"] = [by_index[k] for k in sorted(by_index)]
            except Exception:
                pass

        def save_manifest(locked=False):
            merge_extra_chapters(locked)
            self._save_manifest(manifest_path, manifest)

        # 语速变化后按新语速重做，清单也要同步成新值，否则下次又误判为无需重做
        manifest["rate"] = rate
        # 章节汇总随每次提交刷新，供手机端直接列出"哪些章节有预合成"
        if chapters:
            manifest["chapters"] = chapters
        merge_extra_chapters()
        entries = manifest.setdefault("entries", {})
        # 提交任务时刷新一次音频索引（可能距上次建索引期间已有新文件），
        # 之后整批句子都走这份索引，不再逐句递归扫盘。
        self.invalidate_hash_index()
        hash_index = self._build_hash_index()
        # splitTotal = 最近一次提交时的「当前分句全书句数」，是统计口径的唯一权威。
        # 旧实现用 max(len(entries), len(texts)) 当 total，但 entries 是跨音色/跨历史
        # 分句累积的（换音色、改断句后旧 hash 一直留着），越滚越大，导致前端出现
        # 「已预合成 1767/702」分子超分母的错乱数字。分开存，重启也在。
        try:
            with self.lock:
                submitted_hashes = len((self.jobs.get(key) or {}).get("allHashes") or [])
        except Exception:
            submitted_hashes = len(texts)
        submitted_hashes = max(len(texts), submitted_hashes)
        manifest["splitTotal"] = submitted_hashes
        # 提交时就写 splitHashes：任务中途中断/关窗口时，进度统计仍有依据，
        # 不会退化成「有音频却显示 0/N」。（完成时 _run 末尾会用全量再覆盖一次。）
        manifest["splitHashes"] = [self.text_hash(t) for t in texts]
        manifest["total"] = max(len(entries), submitted_hashes)
        # 过滤掉已存在音频的重复句，支持断点续合成。
        # ★ 覆盖模式(force=true)同样跳过「当前音色自己」已有真实音频的句子：
        #   覆盖到中途断了再点，只补自己还没有的句子，已经用自己的音色合成过的直接
        #   跳过——只看「是不是自己」，不管语速/声调变没变，都不重复覆盖。
        # 补做模式（非 force）额外跨音色复用：任意音色已有真实音频的句子也跳过，
        # 朗读端本来就按 hash 跨音色命中，因此跳过是安全的。
        todo = []
        reused = 0
        # 简繁双口径：一句的原文 hash 与简体 hash 都算「同一句」，
        # 旧清单(简体)与新提交(繁体)能互相命中，已合成的句子不再被当成待做
        # 排到队头——这正是「补做先做真正缺的」的前提。
        def audio_exists_for(hs):
            """只查当前音色目录里是否已有真实音频（覆盖/补做都据此跳过）。"""
            for hh in hs:
                old = self._entry_file_path(d, entries.get(hh) or {}, hh, hash_index)
                if hh in entries and old and os.path.getsize(old) > 1000:
                    return hh
            return None
        for i, text in enumerate(texts):
            h = self.text_hash(text)
            ch, cht = chapter_of[i] if i < len(chapter_of) else (None, "")
            chapter_name = self.safe_name(
                cht or (("第%02d章" % (ch + 1)) if ch is not None else ""), "未分章节"
            )
            rel = os.path.join(chapter_name, "第%04d句_%s.mp3" % (i + 1, h)).replace("\\", "/")
            hit = audio_exists_for(self.text_hashes(text))
            if hit:
                # 当前音色自己已有真实音频：补做/覆盖都跳过。
                # 旧清单可能没有章节字段，命中缓存时顺便补上；旧文件不强行搬家，
                # 继续用清单里的 file 读取，下次全量重合成才会换成新目录名。
                e = entries.get(hit) or {}
                if ch is not None and e.get("chapter") is None:
                    e["chapter"] = ch
                if cht and not e.get("chapterTitle"):
                    e["chapterTitle"] = cht
                if e.get("order") is None:
                    e["order"] = i + 1
                reused += 1
                continue
            # 当前音色没有，但其它音色已合成过这一句：只在补做模式跨音色复用。
            # 覆盖模式必须用当前音色重做这句，绝不拿别的音色的音频顶替。
            if not force and any(self.find_audio_by_hash(hh) for hh in self.text_hashes(text)):
                reused += 1
                continue
            todo.append((i, text, h, ch, cht, rel))

        def update(state=None, done_delta=0, err_delta=0, last_error=None, current=None, index=None):
            with self.lock:
                job = self.jobs.get(key)
                if not job:
                    return
                if state:
                    job["state"] = state
                job["done"] = min(job["total"], job["done"] + done_delta)
                job["errors"] += err_delta
                if last_error is not None:
                    job["lastError"] = last_error
                if current is not None:
                    job["currentText"] = current
                if index is not None:
                    job["currentIndex"] = index

        update(done_delta=(len(texts) - len(todo)))
        log("预合成开始 %s/%s 共 %d 句（复用已有 %d，待合成 %d，%d 路并行）" %
            (book_name, voice, len(texts), len(texts) - len(todo), len(todo), workers), "INFO")
        # 页面关闭/取消后必须停下：前端每 3 秒轮询一次并刷新 lastSeen，
        # 若长时间没有任何页面在查询（关了浏览器/切走），看门狗自动取消。
        # 手机远程下达的任务带 persist，不受看门狗约束，只在显式取消时停。
        WATCHDOG_SECONDS = 20
        def should_stop():
            with self.lock:
                job = self.jobs.get(key)
                if not job:
                    return True, "gone"
                if job.get("state") in ("cancelling", "cancelled"):
                    job["state"] = "cancelled"
                    return True, "cancelled"
                seen = float(job.get("lastSeen") or job.get("startedAt") or time.time())
                if not job.get("persist") and time.time() - seen > WATCHDOG_SECONDS:
                    job["state"] = "cancelled"
                    job["lastError"] = "页面已关闭或离开，预合成自动停止"
                    return True, "watchdog"
            return False, ""

        stopped_reason = ""

        def process_one(idx, text, h, ch=None, cht="", rel=""):
            """合成单句并落盘；返回 (是否成功, 停止原因)。"""
            # worker 真正开跑前再查一次，取消后不再发起新的 GPU 推理。
            stop, reason = should_stop()
            if stop:
                return False, reason
            # GPT 偶发返回空音频（显存竞争/模型未就绪），隔一小会儿重试一次，
            # 能救回绝大多数失败句，避免整本里零星缺句还要用户手动重跑。
            last_err = None
            for attempt in range(2):
                try:
                    _wav_name, data, duration, _mime = self.app.synth(text, voice, rate)
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    if attempt == 0:
                        time.sleep(1.5)
            if last_err is not None:
                raise last_err
            # 合成耗时较长（GPT 每句数秒），写盘前再查一次取消/看门狗
            stop, reason = should_stop()
            if stop:
                return False, reason
            rel = rel or ("第%04d句_%s.mp3" % (idx + 1, h))
            mp3 = os.path.join(d, *[p for p in str(rel).split("/") if p])
            os.makedirs(os.path.dirname(mp3), exist_ok=True)
            ok = self._to_mp3(data, mp3)
            if not ok:
                # ffmpeg 不可用或失败时退回原始音频：按魔数写正确扩展名，
                # 不再一律 .bin（WebView 认不出 octet-stream 的 Blob，会静默不播）。
                fmt = self.sniff_format(data)
                mp3 = os.path.splitext(mp3)[0] + "." + fmt
                with open(mp3, "wb") as f:
                    f.write(data)
            else:
                fmt = "mp3"
            with self.lock:
                entry = {
                    "duration": duration, "size": os.path.getsize(mp3),
                    "file": os.path.relpath(mp3, d).replace("\\", "/"),
                    "format": fmt, "order": idx + 1, "text": text, "rate": rate
                }
                if ch is not None:
                    entry["chapter"] = ch
                if cht:
                    entry["chapterTitle"] = cht
                entries[h] = entry
                # 新音频即时进索引，同一次任务里其它音色/书的复用判断能立刻命中。
                self._build_hash_index()[str(h).lower()] = mp3
            return True, ""

        # 有限并行的滑动窗口：始终保持最多 workers 句在合成，
        # 完成一句立刻补下一句；取消/看门狗触发后不再提交新任务。
        from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
        from collections import deque
        # 用可被 start() 追加的 deque 代替一次性 iterator：运行中再提交新章节时，
        # 句子直接进这个队列，worker 取完当前批次会接着取新加的。
        queue = deque(todo)
        with self.lock:
            job = self.jobs.get(key)
            if job:
                job["queue"] = queue
                job["enqueuedHashes"] = set(item[2] for item in todo)
                job["allHashes"] = [self.text_hash(t) for t in texts]
                job["extraChapters"] = []

        def next_item():
            with self.lock:
                return queue.popleft() if queue else None

        completed = 0
        failed = []          # 主批次里真正合成失败的句子收在这里，最后统一串行补做一次
        pending = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for _ in range(workers):
                stop, stopped_reason = should_stop()
                if stop:
                    break
                item = next_item()
                if item is None:
                    break
                update(current=item[1], index=item[0])
                pending[pool.submit(process_one, *item)] = item
            while pending and not stopped_reason:
                done_set, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done_set:
                    item = pending.pop(fut)
                    try:
                        ok, reason = fut.result()
                        if ok:
                            update(done_delta=1)
                        if reason:
                            stopped_reason = reason
                    except Exception as e:
                        log("预合成第 %d 句失败: %s" % (item[0], str(e)), "ERR")
                        failed.append((item, str(e)))
                        update(err_delta=1, last_error=str(e)[:200])
                    completed += 1
                    # 每完成一句立即落盘：前端朗读时能立刻命中刚合成好的 MP3，
                    # 不会因清单滞后几步而回退到实时合成（表现为"偶尔要等一下"）。
                    # 写盘时锁住 entries，避免并行线程读到半写状态。
                    with self.lock:
                        save_manifest(True)
                    stop, reason = should_stop()
                    if stop:
                        stopped_reason = reason
                        break
                    nxt = next_item()
                    if nxt is not None:
                        update(current=nxt[1], index=nxt[0])
                        pending[pool.submit(process_one, *nxt)] = nxt

        # 主批次跑完后自动补做一次：并发时模型偶发空音频/显存竞争，改成串行且
        # 稍作停顿再试，命中率最高；这次仍失败就留到用户下次点开始，不再反复卡住。
        if failed and not stopped_reason:
            log("自动补做 %d 句失败句子（串行）" % len(failed), "INFO")
            still_failed = []
            for item, first_error in failed:
                stop, reason = should_stop()
                if stop:
                    stopped_reason = reason
                    break
                time.sleep(0.8)
                try:
                    ok, reason = process_one(*item)
                    if ok:
                        update(done_delta=1, err_delta=-1)
                        with self.lock:
                            save_manifest(True)
                    elif reason:
                        stopped_reason = reason
                        break
                except Exception as e:
                    log("自动补做第 %d 句仍失败: %s" % (item[0], str(e)), "WARN")
                    still_failed.append((item, str(e) or first_error))
                    update(last_error=str(e)[:200])
                    with self.lock:
                        save_manifest(True)
            if still_failed:
                with self.lock:
                    job = self.jobs.get(key)
                    if job:
                        job["lastError"] = "已自动补做一次，仍有 %d 句失败：%s" % (
                            len(still_failed), str(still_failed[0][1])[:120])
                log("自动补做后仍有 %d 句失败，留到下次续跑" % len(still_failed), "WARN")
            else:
                with self.lock:
                    job = self.jobs.get(key)
                    if job and not job.get("errors"):
                        job["lastError"] = ""
        with self.lock:
            job = self.jobs.get(key) or {}
            all_hashes = job.get("allHashes") or [self.text_hash(t) for t in texts]
        # 统计口径含运行中追加的句子；否则追加的句数重启后会被算成历史条目。
        manifest["total"] = max(len(entries), len(all_hashes))
        manifest["splitTotal"] = len(all_hashes)
        manifest["splitHashes"] = list(all_hashes)
        manifest["finishedAt"] = time.time()
        # save_manifest 内部会把 job.extraChapters 合并进章节汇总（按 index 取 max，重复提交不叠加）。
        save_manifest()
        with self.lock:
            job = self.jobs.get(key)
            if job:
                # 关键：不要把 cancelled 覆盖成 done，否则前端会误判“已完成”。
                if job.get("state") in ("cancelling", "cancelled"):
                    job["state"] = "cancelled"
                else:
                    job["state"] = "done"
                job["finishedAt"] = time.time()
                job["currentText"] = ""
                job["currentIndex"] = -1
        if stopped_reason:
            log("预合成已停止(%s) %s/%s 共 %d 句，已完成 %d 句保留" %
                (stopped_reason, book_name, voice, len(all_hashes), len(todo)), "INFO")
        else:
            log("预合成完成 %s/%s 共 %d 句" % (book_name, voice, len(all_hashes)), "INFO")

    @staticmethod
    def _save_manifest(path, manifest):
        # 并行线程 + 前端同时读取 manifest 时，Windows 上固定 .tmp 名会互相
        # 抢占导致 PermissionError（os.replace 失败、清单停在旧状态）。
        # 用线程独立临时名 + 重试规避；写入用临时文件再原子替换，避免半写。
        import threading as _threading
        # 每次落盘都刷新更新时间，手机端据此判断「有新预合成」并增量下载。
        manifest["updatedAt"] = time.time()
        tmp = "%s.tmp.%d" % (path, _threading.get_ident())
        data = json.dumps(manifest, ensure_ascii=False)
        last = None
        for attempt in range(6):
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(tmp, path)
                return True
            except PermissionError as e:
                last = e
                time.sleep(0.05 * (attempt + 1))
            except Exception as e:
                last = e
                break
        log("写 manifest 失败: %s" % last, "WARN")
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False

    @staticmethod
    def _looks_wav(data):
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"

    @staticmethod
    def _to_mp3(data, out_path):
        """把合成音频（wav/mp3）统一转成 64k mp3，失败返回 False。"""
        import shutil
        ff = shutil.which("ffmpeg")
        if not ff:
            return False
        # 先写临时输入，按魔数决定扩展名
        ext = ".wav" if PrebuiltManager._looks_wav(data) else ".mp3"
        tmp_in = out_path + ".in" + ext
        with open(tmp_in, "wb") as f:
            f.write(data)
        tmp_out = out_path + ".tmp.mp3"
        try:
            cmd = [ff, "-y", "-loglevel", "error", "-i", tmp_in,
                   "-vn", "-ac", "1", "-ar", "24000", "-codec:a", "libmp3lame",
                   "-b:a", "64k", tmp_out]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=120, creationflags=NO_WINDOW_FLAGS,
                           startupinfo=hidden_startupinfo())
            if os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 1000:
                os.replace(tmp_out, out_path)
                return True
            return False
        except Exception:
            return False
        finally:
            for p in (tmp_in, tmp_out):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass

    def audio_path(self, book_id, voice, h):
        """返回 (路径, MIME, 格式)。音色/书 ID 不匹配时按 hash 全局兜底。"""
        d, _ = self.book_dir(book_id, voice)
        manifest = self.load_manifest(book_id, voice)
        entry = ((manifest or {}).get("entries") or {}).get(h)
        path = self._entry_file_path(d, entry, h) if entry else None
        if not path:
            path = self.find_audio_by_hash(h)
        if not path:
            return None, None, None
        fmt = self.sniff_format(path)
        return path, self.mime_for_format(fmt), fmt

    def merged_manifest(self, book_id, preferred_voice=""):
        """把同一本书所有音色的清单合成一份（只收磁盘上真实存在的音频）。

        桌面端统计和朗读都用它：换音色后不该显示「没有预合成」，只要任意
        一种音色做过这本书，就能在章节/正文里看到并直接播放。取音频仍走
        /prebuilt/audio，服务端会按 hash 全局兜底，不受 voice key 影响。
        """
        # 朗读面板每 2 秒拉一次这份清单；大败局 4.8MB / 2 万条，每次全盘 walk +
        # 逐条 stat 要 2 秒，界面就每 2 秒顿一下。缓存 3 秒（前端自身也缓存 2 秒）。
        ck = ("merged", str(book_id or ""), str(preferred_voice or ""))
        now = time.time()
        with self._status_stat_lock:
            hit = self._status_stat_cache.get(ck)
            if hit and now - hit[0] < 3:
                return hit[1]
        merged = {"bookId": str(book_id or ""), "bookName": "", "voice": "*",
                  "entries": {}, "chapters": [], "total": 0}
        ranks = {}
        chapter_map = {}
        for folder, _dirs, files in os.walk(self.root):
            if "manifest.json" not in files:
                continue
            try:
                with open(os.path.join(folder, "manifest.json"), "r", encoding="utf-8") as f:
                    m = json.load(f)
            except Exception:
                continue
            if not isinstance(m, dict) or str(m.get("bookId") or "") != str(book_id or ""):
                continue
            voice = str(m.get("voice") or "")
            if not merged["bookName"]:
                merged["bookName"] = str(m.get("bookName") or "")
            try:
                merged["total"] = max(merged["total"], int(m.get("total") or 0))
            except Exception:
                pass
            for c in (m.get("chapters") or []):
                if not isinstance(c, dict) or c.get("index") is None:
                    continue
                idx = int(c.get("index") or 0)
                cur = chapter_map.setdefault(idx, {"index": idx, "title": "", "total": 0})
                if c.get("title") and not cur["title"]:
                    cur["title"] = str(c.get("title"))
                cur["total"] = max(cur["total"], int(c.get("total") or 0))
            for h, e in ((m.get("entries") or {}).items()):
                path = self._entry_file_path(folder, e or {}, h)
                if not path:
                    continue
                try:
                    if os.path.getsize(path) <= 100:
                        continue
                except OSError:
                    continue
                # 同一句（hash 相同）可能用多个音色合成过：每个音色的音频都存在，
                # 章节表要把它们都列出来，不能只保留一个。用 voices 数组记录全部。
                if h in merged["entries"]:
                    exist = merged["entries"][h]
                    vs = exist.setdefault("voices", [exist.get("voice", "")])
                    if voice and voice not in vs:
                        vs.append(voice)
                    # 当前音色优先作为默认 voice（播放时取它），其余音色仍在 voices 里
                    if voice == preferred_voice:
                        exist["voice"] = voice
                    continue
                item = dict(e or {})
                item["voice"] = voice
                item["voices"] = [voice] if voice else []
                merged["entries"][h] = item
        merged["chapters"] = [chapter_map[k] for k in sorted(chapter_map)]
        merged["total"] = max(merged["total"], len(merged["entries"]))
        merged["done"] = len(merged["entries"])
        with self._status_stat_lock:
            self._status_stat_cache[ck] = (now, merged)
        return merged


class Handler(BaseHTTPRequestHandler):
    app = None  # type: TtsApp
    bind_host = "127.0.0.1"

    def log_message(self, fmt, *args):
        # 写文件日志，静默运行不弹窗口
        log(fmt % args, "REQ")

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        # 上传书籍用 X-Book-Id / X-File-Name / X-File-Type，预检必须放行，
        # 否则 POST 直接在浏览器侧报「Failed to fetch」，请求根本到不了代理。
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-Book-Id, X-File-Name, X-File-Type, X-Voice, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Expose-Headers", "Content-Disposition")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    @staticmethod
    def _local_ips():
        """列出本机局域网 IPv4（排除回环），供手机端填入地址。"""
        ips = []
        try:
            host = socket.gethostname()
            for info in socket.getaddrinfo(host, None, socket.AF_INET):
                ip = info[4][0]
                if ip and ip != "127.0.0.1" and ip not in ips:
                    ips.append(ip)
        except Exception:
            pass
        # 部分系统 gethostname 解析不到，再用 UDP connect 取出口地址
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and ip != "127.0.0.1" and ip not in ips:
                ips.append(ip)
        except Exception:
            pass
        return ips

    def _proxy_sync(self, method, body=None):
        """把 /api/* 转发到桌面 C++ 同步服务（它只绑 127.0.0.1）。

        手机端连本服务的 0.0.0.0:8766 即可访问同步，无需改动或重编译桌面 exe。
        """
        target = "http://127.0.0.1:8765" + self.path
        headers = {}
        if body is not None:
            for name in ("Content-Type", "X-Book-Id", "X-File-Name", "X-File-Type"):
                val = self.headers.get(name)
                if val:
                    headers[name] = val
        req = urllib.request.Request(target, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
                ctype = resp.headers.get("Content-Type", "application/json")
                status = resp.status
        except urllib.error.HTTPError as e:
            data = e.read()
            ctype = "application/json"
            status = e.code
        except Exception as e:
            self._json({"error": "桌面同步服务不可用: " + str(e)}, 502)
            return
        # /api/info 里的端口是 8765，手机必须走 8766 代理，改掉避免误连
        if urlparse(self.path).path == "/api/info":
            try:
                info = json.loads(data.decode("utf-8"))
                info["port"] = 8766
                ips = self._local_ips()
                if ips:
                    info["addresses"] = ips
                data = json.dumps(info, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self):
        # 手机端通过 8766 代理删除电脑书库里的书（含只剩元数据、文件缺失的旧记录）
        if urlparse(self.path).path.startswith("/api/"):
            self._proxy_sync("DELETE")
            return
        self._json({"error": "未找到"}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            length = int(self.headers.get("Content-Length", "0"))
            self._proxy_sync("PUT", self.rfile.read(length) if length else None)
            return
        self._json({"error": "未找到"}, 404)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/gpt/policy":
            self._json({"ok": True, "autoRelease": GPT_AUTO_RELEASE})
            return
        if path == "/prebuilt/cancel":
            # 页面卸载时 sendBeacon/图片请求可能用 GET，支持同样的取消语义
            qs = parse_qs(urlparse(self.path).query)
            book_id = (qs.get("bookId") or [""])[0]
            voice = (qs.get("voice") or [""])[0]
            key = self.app.prebuilt.status_key(book_id, voice)
            with self.app.prebuilt.lock:
                job = self.app.prebuilt.jobs.get(key)
                if job and job.get("state") in ("running", "cancelling"):
                    job["state"] = "cancelling"
                    job["lastSeen"] = 0
            self._json({"ok": True})
            return
        if path == "/prebuilt/jobs":
            # 服务管理器：一次列出所有预合成任务（在跑/排队/刚结束），不必按书+音色逐个查。
            # 关键：管理器轮询等同于「页面还开着」，刷新 running 任务的 lastSeen，
            # 否则 20 秒看门狗会把正在合成的任务当成「页面关了」自动取消。
            jobs = []
            now = time.time()
            with self.app.prebuilt.lock:
                for key, job in self.app.prebuilt.jobs.items():
                    state = job.get("state") or ""
                    finished = float(job.get("finishedAt") or 0)
                    # 已结束超过 5 分钟的不再列出，只留在跑/排队/刚结束的
                    if state in ("done", "cancelled", "failed", "error") and finished and now - finished > 300:
                        continue
                    if state in ("running", "cancelling", "queued"):
                        job["lastSeen"] = now
                    voice = str(job.get("voice") or "")
                    need_port = 9883 if voice == "gpt_shijuju" else (
                        GPT_MANBO_PORTS[0] if GPT_MANBO_PORTS else 9880)
                    jobs.append({
                        "key": key,
                        "bookId": job.get("bookId") or "",
                        "bookName": job.get("bookName") or "",
                        "voice": voice,
                        "state": state,
                        "done": job.get("done", 0), "total": job.get("total", 0),
                        "errors": job.get("errors", 0),
                        "startedAt": job.get("startedAt", 0), "finishedAt": finished,
                        "engineLoading": bool(voice.startswith("gpt_") and
                            state in ("running", "cancelling", "queued") and
                            not _port_listening(need_port)),
                    })
            self._json({"ok": True, "jobs": jobs})
            return
        if path == "/live/status":
            # 实时合成（非预合成）当前在干什么：正在合成哪句、音色、耗时、累计句数。
            # 只读内存状态，不扫盘、不加载模型，管理器 2 秒轮询无压力。
            with self.app.live_lock:
                live = dict(self.app.live)
                # 朗读页停止/关掉后不再上报队列，超过 12 秒就当队列已散，避免管理器一直挂着旧句
                if live.get("queue") and time.time() - live.get("queueAt", 0) > 12:
                    live["queue"] = []
            live["ok"] = True
            self._json(live)
            return
        if path == "/health":
            # 这里只读状态，绝不触发加载：打开阅读器不应该把模型拉进显存。
            self._json({
                "ok": True,
                "engine": "sherpa-onnx",
                "model": os.path.basename(self.app.model_dir),
                "sampleRate": self.app.sample_rate,
                "speakers": self.app.num_speakers,
                "loadSeconds": self.app.load_seconds,
                "kokoroReady": self.app.tts is not None,
                "gptReady": any(_port_listening(p) for p in GPT_MANBO_PORTS),
                "gptV4Ready": _port_listening(9883),
                "gptLoading": gpt_loading()
            })
            return
        if path == "/voices":
            self._json(self.app.voices())
            return
        if path == "/prebuilt/config":
            # 手机远程预合成时直接从电脑读真实参数，不再靠手机本地设置猜音色。
            self._json({
                "ok": True,
                "model": os.path.basename(self.app.model_dir),
                "sampleRate": self.app.sample_rate,
                "speakers": self.app.num_speakers,
                "voices": self.app.voices(),
                "workers": {"default": self.app.prebuilt.default_workers,
                            "max": self.app.prebuilt.max_workers},
                "rate": {"min": 50, "max": 200, "default": 100},
                "gptReady": any(_port_listening(p) for p in GPT_MANBO_PORTS),
                "gptV4Ready": _port_listening(9883),
                "gptLoading": gpt_loading(),
                "gptPorts": list(GPT_MANBO_PORTS)
            })
            return
        if path.startswith("/audio/"):
            name = os.path.basename(unquote(path[len("/audio/"):]))
            wav_path = os.path.join(self.app.cache_dir, name)
            if not name.endswith(".wav") or not os.path.exists(wav_path):
                self._json({"error": "音频不存在"}, 404)
                return
            with open(wav_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/prebuilt/list":
            self._json({"ok": True, "books": self.app.prebuilt.list_books()})
            return
        if path == "/prebuilt/status":
            qs = parse_qs(urlparse(self.path).query)
            book_id = (qs.get("bookId") or [""])[0]
            voice = (qs.get("voice") or [""])[0]
            st = self.app.prebuilt.status(book_id, voice)
            # 任务刚提交、模型还在加载时，前端优先显示「正在加载语音引擎」，
            # 而不是让用户看着 0/N 的进度以为卡死。
            need_port = 9883 if voice == "gpt_shijuju" else (GPT_MANBO_PORTS[0] if GPT_MANBO_PORTS else 9880)
            st["engineLoading"] = bool(voice.startswith("gpt_") and
                                       st.get("state") in ("running", "cancelling") and
                                       not _port_listening(need_port))
            self._json({"ok": True, **st})
            return
        if path == "/prebuilt/audio":
            qs = parse_qs(urlparse(self.path).query)
            book_id = (qs.get("bookId") or [""])[0]
            voice = (qs.get("voice") or [""])[0]
            h = (qs.get("hash") or [""])[0]
            audio_path, mime, fmt = self.app.prebuilt.audio_path(book_id, voice, h)
            if not audio_path:
                self._json({"error": "预合成音频不存在"}, 404)
                return
            with open(audio_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("X-Audio-Format", fmt or "bin")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/prebuilt/manifest-all":
            qs = parse_qs(urlparse(self.path).query)
            book_id = (qs.get("bookId") or [""])[0]
            voice = (qs.get("voice") or [""])[0]
            self._json({"ok": True,
                        "manifest": self.app.prebuilt.merged_manifest(book_id, voice)})
            return
        if path == "/prebuilt/manifest":
            qs = parse_qs(urlparse(self.path).query)
            book_id = (qs.get("bookId") or [""])[0]
            voice = (qs.get("voice") or [""])[0]
            manifest = self.app.prebuilt.load_manifest(book_id, voice)
            if not manifest:
                self._json({"error": "未找到预合成清单"}, 404)
                return
            self._json({"ok": True, "manifest": manifest})
            return
        if path == "/pc-info":
            self._json({"ok": True, "addresses": self._local_ips(), "port": 8766})
            return
        if path == "/app-version":
            apk = _apk_path()
            version_code = 0
            version_name = ""
            gradle = None
            if apk:
                # 从 android/app/build.gradle 读取版本，避免维护独立版本号。
                # 源码 build.gradle 在项目根 android/app/，部署目录里不存在；
                # 从 HERE 逐级向上找，覆盖 dist/windows/tts 与 tts/ 两种运行位置。
                base = HERE
                for _ in range(5):
                    g = os.path.join(base, "android", "app", "build.gradle")
                    if os.path.isfile(g):
                        gradle = g
                        break
                    g2 = os.path.join(base, "app", "build.gradle")
                    if os.path.isfile(g2):
                        gradle = g2
                        break
                    base = os.path.dirname(base)
            if gradle:
                try:
                    with open(gradle, "r", encoding="utf-8", errors="ignore") as f:
                        text = f.read()
                    import re
                    m = re.search(r"versionCode\s+(\d+)", text)
                    if m: version_code = int(m.group(1))
                    m = re.search(r'versionName\s+"([^"]+)"', text)
                    if m: version_name = m.group(1)
                except Exception:
                    pass
            self._json({"ok": bool(apk), "versionCode": version_code,
                        "versionName": version_name,
                        "size": os.path.getsize(apk) if apk else 0})
            return
        if path == "/app.apk":
            apk = _apk_path()
            if not apk:
                self._json({"error": "未找到 APK，请先在电脑上导出"}, 404)
                return
            try:
                with open(apk, "rb") as f:
                    data = f.read()
            except Exception as e:
                self._json({"error": "读取 APK 失败：" + str(e)}, 500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="Reader.apk"')
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/api/"):
            self._proxy_sync("GET")
            return
        self._json({"error": "未找到"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        if path == "/gpt/policy":
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            except Exception:
                payload = {}
            auto = save_gpt_policy(payload.get("autoRelease", True))
            self._json({"ok": True, "autoRelease": auto})
            return
        if path == "/gpt/warm":
            # 轻量预热：只后台拉起对应 GPT 音色的模型进程，不等待加载完成、不阻塞。
            # 前端点朗读时先打这个请求，让模型加载与朗读页准备并行，缩短首句等待。
            voice = str(self.headers.get("X-Voice", "") or "")
            cfg = GPT_VOICE_MAP.get(voice)
            if not cfg:
                # 非 GPT 音色（Kokoro/SAPI 等）无需预热，绝不误拉起占显存的模型。
                self._json({"ok": True, "port": 0, "skipped": True})
                return
            target_port = (cfg[5] if cfg and len(cfg) > 5 and cfg[5] else GPT_MANBO_PORTS[0])
            ensure_gpt_sovits(wait_seconds=0, port=int(target_port))
            self._json({"ok": True, "port": int(target_port)})
            return
        if path == "/live/queue":
            # 朗读页把「正在合成 + 接下来几句」报上来，服务管理器实时显示队列。
            # 只存文本，不扫盘不加载模型；浏览器停止朗读后不再报，状态查询侧会自动过期。
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
                queue = payload.get("queue") or []
                queue = [str(x)[:120] for x in queue if isinstance(x, str)][:4]
            except Exception:
                queue = []
            with self.app.live_lock:
                self.app.live["queue"] = queue
                self.app.live["queueAt"] = time.time()
            self._json({"ok": True, "queue": queue})
            return
        if path == "/gpt/release":
            # 释放 GPT 音色进程回收显存。管理器「释放显存」按钮、主程序关窗都调这里。
            # port 省略=全释放；force=true=连端口反查到的进程一起停（覆盖历史遗留进程）。
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            except Exception:
                payload = {}
            port = payload.get("port")
            force = bool(payload.get("force", True))
            # 主程序关窗走这条（8765 已停）：延后到宽限期再关，重启不用重新加载模型。
            # 管理器手动点「释放显存」时 8765 仍在线，仍然立即释放。
            if force and note_client_close():
                self._json({"ok": True, "stopped": [], "deferred": True})
                return
            stopped = gpt_release(port, force=force)
            self._json({"ok": True, "stopped": stopped})
            return
        if path == "/prebuilt/start":
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                result = self.app.prebuilt.start(payload)
                self._json({"ok": True, **result})
            except Exception as e:
                log("预合成启动失败: " + traceback.format_exc(), "ERR")
                self._json({"error": str(e)}, 400)
            return
        if path == "/prebuilt/delete":
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except Exception:
                payload = {}
            book_id = str(payload.get("bookId") or self.headers.get("X-Book-Id", ""))
            voice = str(payload.get("voice") or self.headers.get("X-Voice", "") or "")
            if not book_id:
                self._json({"error": "缺少 bookId"}, 400)
                return
            result = self.app.prebuilt.delete_book(book_id, voice)
            self._json({"ok": True, **result})
            return
        if path == "/prebuilt/cancel":
            # 停止当前预合成任务。POST 用 header / JSON，GET 用 query，
            # 便于页面关闭时用 sendBeacon 或 img.src 可靠发出。
            qs = parse_qs(urlparse(self.path).query)
            book_id = self.headers.get("X-Book-Id", "") or (qs.get("bookId") or [""])[0]
            voice = self.headers.get("X-Voice", "") or (qs.get("voice") or [""])[0]
            if length:
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    book_id = payload.get("bookId", book_id)
                    voice = payload.get("voice", voice)
                except Exception:
                    pass
            key = self.app.prebuilt.status_key(str(book_id), str(voice))
            with self.app.prebuilt.lock:
                job = self.app.prebuilt.jobs.get(key)
                if job and job.get("state") in ("running", "cancelling"):
                    job["state"] = "cancelling"
                    job["lastSeen"] = 0  # 触发看门狗立即停，不必等当前句合成完
            self._json({"ok": True})
            return
        if path.startswith("/api/"):
            self._proxy_sync("POST", self.rfile.read(length) if length else None)
            return
        if path != "/tts":
            self._json({"error": "未找到"}, 404)
            return
        _req = ""
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            _text = str(payload.get("text", "") or "")
            _voice = str(payload.get("voice", "") or "")
            _req = str(payload.get("requestId", "") or "")
            # 串行排队：先登记这句在排队（含 reqId，供朗读页判定），但不改当前合成句。
            with self.app.live_lock:
                self.app.live["queued"] = self.app.live.get("queued", 0) + 1
                if _req:
                    _q = self.app.live.setdefault("queuedReqIds", [])
                    if _req not in _q:
                        _q.append(_req)
            with self.app.live_synth_lock:
                # 真正轮到这句才更新状态——等待中的句子绝不覆盖「正在合成」那句。
                with self.app.live_lock:
                    self.app.live["queued"] = max(0, self.app.live.get("queued", 1) - 1)
                    if _req:
                        _q = self.app.live.setdefault("queuedReqIds", [])
                        if _req in _q:
                            _q.remove(_req)
                        self.app.live["activeReqId"] = _req
                    self.app.live.update({
                        "state": "synthesizing", "text": _text[:200], "voice": _voice,
                        "startedAt": time.time(), "error": ""
                    })
                _t0 = time.time()
                _ok = False
                try:
                    wav_name, data, duration, mime = self.app.synth(
                        _text, _voice, payload.get("rate", 100)
                    )
                    _ok = True
                finally:
                    with self.app.live_lock:
                        self.app.live["state"] = "idle"
                        self.app.live["finishedAt"] = time.time()
                        self.app.live["lastDuration"] = round(time.time() - _t0, 3)
                        self.app.live["doneSince"] = time.time()
                        if _ok:
                            self.app.live["totalCount"] += 1
                            if _req:
                                _done = self.app.live.setdefault("doneReqIds", [])
                                _done.append(_req)
                                if len(_done) > 200:
                                    del _done[:-200]
                        if _req and self.app.live.get("activeReqId") == _req:
                            self.app.live["activeReqId"] = ""
            # 合成完顺手检查缓存上限（内部 5 分钟节流，不会每次都扫盘）
            self.app.prune_audio_cache()
            host = self.headers.get("Host", "%s:8766" % self.bind_host)
            # 非 wav（如 GPT-SoVITS 返回 mp3）只用 data URL，按真实 MIME 播放
            audio_url = "http://%s/audio/%s" % (host, wav_name) if mime == "audio/wav" else ""
            self._json({
                "ok": True,
                "audioUrl": audio_url,
                "audio": base64.b64encode(data).decode("ascii"),
                "mime": mime,
                "format": "mp3" if mime == "audio/mpeg" else "wav",
                "duration": duration
            })
        except Exception as e:
            with self.app.live_lock:
                self.app.live["state"] = "idle"
                self.app.live["error"] = str(e)[:200]
                self.app.live["finishedAt"] = time.time()
                if _req:
                    if self.app.live.get("activeReqId") == _req:
                        self.app.live["activeReqId"] = ""
                    _failed = self.app.live.setdefault("failedReqIds", [])
                    _failed.append(_req)
                    if len(_failed) > 200:
                        del _failed[:-200]
                    if _req in self.app.live.get("queuedReqIds", []):
                        self.app.live["queuedReqIds"].remove(_req)
            log("合成失败: " + traceback.format_exc(), "ERR")
            self._json({"error": str(e)}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()

    cache_dir = os.path.join(HERE, "cache")
    load_gpt_policy()  # 显存策略从配置文件读入，与客户端是否在线无关
    log("服务启动中 python=%s 模型=%s 端口=%d" % (sys.executable, args.model, args.port))
    if not os.path.exists(os.path.join(args.model, "model.onnx")):
        log("模型文件不存在: " + os.path.join(args.model, "model.onnx"), "ERR")
    try:
        app = TtsApp(args.model, cache_dir)
    except Exception:
        log("模型加载失败:\n" + traceback.format_exc(), "ERR")
        raise
    # 整本书预合成：音频落在 cache/prebuilt，供桌面与安卓端直接播放
    app.prebuilt = PrebuiltManager(app, os.path.join(cache_dir, "prebuilt"))
    Handler.app = app
    Handler.bind_host = args.host
    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except Exception:
        log("端口绑定失败:\n" + traceback.format_exc(), "ERR")
        raise
    log("AI TTS 就绪 http://%s:%d  speakers=%d sampleRate=%d（模型按需加载）" %
        (args.host, args.port, app.num_speakers, app.sample_rate))
    # 不再开机预热 GPT-SoVITS：v2/v4 各占数 GB 显存，不用就别加载。
    # 第一次真正使用 GPT 音色时由 _synth_gpt -> ensure_gpt_sovits 按需拉起，
    # 前端同时显示「正在加载语音引擎…」。Kokoro 也只在用到时加载。
    # 空闲回收守护线程：10 分钟没用到且没有在跑的预合成任务就释放 GPT 进程。
    threading.Thread(target=gpt_idle_reaper_loop, daemon=True).start()
    threading.Thread(target=client_exit_watchdog_loop, args=(server,), daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()

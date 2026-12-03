#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键体检：检查本机是否已具备"和用户完全一样"的全部朗读功能。

被 下载管理器.py 调用（网页「一键体检」），也可单独运行：
    python 模型下载/体检.py

检查项分三组：
  A. 基础朗读（Kokoro / sherpa-onnx，8766）
  B. GPT 音色底座（整合包 + 底模 + runtime）
  C. 5 个音色资产（参考音频 + 诗歌剧专属权重）
每项给出 ok / warn / miss 与说明，最后汇总"能不能达到完全一样"。
"""
import json
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "ai-voice", "GPT-SoVITS-v5", "GPT-SoVITS-v5-20261006")
KOKORO = os.path.join(ROOT, "tts", "models", "kokoro-multi-lang-v1_0")
TTS_PY = os.path.join(ROOT, "tts", "tts_server.py")
MANIFEST = os.path.join(HERE, "音色清单.json")


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.1f %s" % (n, u)
        n /= 1024
    return "%.1f GB" % n


def port_listening(port, timeout=0.2):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def fitem(name, path, min_size=0):
    """生成一个文件检查项。"""
    if not os.path.isfile(path):
        return {"name": name, "level": "miss", "detail": "缺少：" + os.path.relpath(path, ROOT)}
    sz = os.path.getsize(path)
    if min_size and sz < min_size:
        return {"name": name, "level": "miss",
                "detail": "文件过小（%s），可能未下载完整" % human(sz)}
    return {"name": name, "level": "ok", "detail": human(sz)}


def load_voices():
    """优先从装配后的音色清单读，回退到内置列表。"""
    if os.path.isfile(MANIFEST):
        try:
            with open(MANIFEST, encoding="utf-8") as f:
                return json.load(f).get("voices", [])
        except Exception:
            pass
    # 内置兜底（与 tts_server.py GPT_VOICES 一致）
    return [
        {"id": "gpt_dafeiyu", "name": "大肥鱼·甜美女声", "ref": "refs/cn_dafeiyu.wav", "prompt": "什么嘛，这么简单的事情，你居然专门跑来问我。", "lang": "zh", "port": None},
        {"id": "gpt_cn_manbo", "name": "曼波·中文口播", "ref": "refs/cn_manbo.wav", "prompt": "终于吃到北京烤鸭的兄弟们", "lang": "zh", "port": None},
        {"id": "gpt_bili_yunxi", "name": "B站·云希风解说男声", "ref": "refs/cn_male_steady.wav", "prompt": "安徽六岁女童被伤案告破女童母亲及同居男子被拘", "lang": "zh", "port": None},
        {"id": "gpt_wushi", "name": "巫师财经·解说男声", "ref": "refs/cn_wushi.wav", "prompt": "很多脏事儿，在东南亚，执法者是会亲自下场参与这门生意的，这为后面他的布局买下了伏笔。", "lang": "zh", "port": None},
        {"id": "gpt_shijuju", "name": "诗歌剧·v4微调模型", "ref": "refs/cn_shijuju.wav", "prompt": "有些人见了面也不知该说些什么。", "lang": "zh", "port": 9883,
         "weights": ["weights_shijuju/诗歌剧-e15.ckpt", "weights_shijuju/诗歌剧_e6_s2370_l32.pth"]},
    ]


def run():
    groups = []

    # ---- A. 基础朗读 ----
    a = []
    a.append(fitem("朗读服务程序", TTS_PY))
    a.append(fitem("Kokoro 主模型 model.onnx", os.path.join(KOKORO, "model.onnx"), 300 * 1024 * 1024))
    a.append(fitem("Kokoro 音色库 voices.bin", os.path.join(KOKORO, "voices.bin")))
    a.append(fitem("Kokoro 中文词表 lexicon-zh.txt", os.path.join(KOKORO, "lexicon-zh.txt")))
    a.append({"name": "基础朗读服务 8766", "level": "ok" if port_listening(8766) else "warn",
              "detail": "正在运行" if port_listening(8766) else "未运行（双击「启动阅读器.bat」会自动拉起）"})
    groups.append({"title": "A. 基础朗读（Kokoro，纯 CPU，开箱即用）", "items": a})

    # ---- B. GPT 音色底座 ----
    b = []
    b.append(fitem("整合包启动器 launch_api.py", os.path.join(PKG, "launch_api.py")))
    b.append(fitem("整合包自带 Python runtime", os.path.join(PKG, "runtime", "python.exe")))
    b.append(fitem("GPT 底模 s1v3.ckpt", os.path.join(PKG, "GPT_SoVITS", "pretrained_models", "s1v3.ckpt"), 100 * 1024 * 1024))
    b.append(fitem("SoVITS 底模 s2Gv5turbo.pth", os.path.join(PKG, "GPT_SoVITS", "pretrained_models", "gsv-v5-pretrained", "s2Gv5turbo.pth"), 100 * 1024 * 1024))
    b.append(fitem("声码器 vocoder.pth", os.path.join(PKG, "GPT_SoVITS", "pretrained_models", "gsv-v5-pretrained", "vocoder.pth")))
    b.append({"name": "GPT 推理服务 9880", "level": "ok" if port_listening(9880) else "warn",
              "detail": "正在运行" if port_listening(9880) else "未运行（整合包就绪后随 8766 自动拉起）"})
    groups.append({"title": "B. GPT 音色底座（整合包，约 18GB，需 N 卡）", "items": b})

    # ---- C. 5 个音色资产 ----
    c = []
    voices = load_voices()
    if not voices:
        c.append({"name": "音色清单", "level": "miss", "detail": "未找到音色清单.json，且内置列表为空"})
    for v in voices:
        vid = v.get("id", "?")
        vname = v.get("name", vid)
        ref = os.path.join(PKG, v.get("ref", "").replace("/", os.sep))
        c.append(fitem("音色 [%s] 参考音频" % vname, ref))
        for w in v.get("weights", []):
            c.append(fitem("音色 [%s] 专属权重 %s" % (vname, os.path.basename(w)),
                           os.path.join(PKG, w.replace("/", os.sep)), 10 * 1024 * 1024))
        if v.get("port"):
            c.append({"name": "音色 [%s] 专属服务 %d" % (vname, v["port"]),
                      "level": "ok" if port_listening(v["port"]) else "warn",
                      "detail": "正在运行" if port_listening(v["port"]) else "未运行（显存≥20GB 才自动拉起）"})
    groups.append({"title": "C. 音色资产（参考音频 + 专属权重，音色包提供）", "items": c})

    # ---- 汇总 ----
    flat = [it for g in groups for it in g["items"]]
    n_miss = sum(1 for it in flat if it["level"] == "miss")
    n_warn = sum(1 for it in flat if it["level"] == "warn")
    n_ok = sum(1 for it in flat if it["level"] == "ok")
    if n_miss == 0:
        conclusion = "全部文件已就绪，能达到与作者完全一样的朗读功能。"
    else:
        conclusion = "还缺 %d 项文件，按下面「缺什么」用下载管理器补齐。" % n_miss
    missing = [it for it in flat if it["level"] == "miss"]

    return {
        "groups": groups,
        "summary": {"ok": n_ok, "warn": n_warn, "miss": n_miss, "conclusion": conclusion},
        "missing": [{"name": it["name"], "detail": it["detail"]} for it in missing],
    }


def main():
    r = run()
    print("=" * 60)
    print("朗读功能一键体检")
    print("=" * 60)
    for g in r["groups"]:
        print("\n" + g["title"])
        for it in g["items"]:
            mark = {"ok": "[OK]  ", "warn": "[WARN]", "miss": "[MISS]"}[it["level"]]
            print("  %s %-38s %s" % (mark, it["name"], it["detail"]))
    s = r["summary"]
    print("\n" + "-" * 60)
    print("汇总：就绪 %d 项，警告 %d 项，缺失 %d 项" % (s["ok"], s["warn"], s["miss"]))
    print(s["conclusion"])
    if r["missing"]:
        print("\n缺什么：")
        for m in r["missing"]:
            print("  -", m["name"], ":", m["detail"])
    return 0 if s["miss"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把自己电脑上正在用的 GPT 音色资产打成一个可分发的 zip 包。

使用者（作者）在自己电脑上运行本脚本，把"下载完就能复现全部音色"所需的
参考音频、专属权重、音色清单打包成 音色资产包.zip。别人用「下载管理器」
下载这个包（放到任意网盘/直链），解压后即可自动装配出完全相同的 5 个音色。

打包内容（相对整合包根目录）：
  - refs/cn_dafeiyu.wav / cn_manbo.wav / cn_male_steady.wav / cn_wushi.wav / cn_shijuju.wav
    （4 个零样本音色的参考音频 + 诗歌剧微调音色的参考音频）
  - weights_shijuju/诗歌剧-e15.ckpt + 诗歌剧_e6_s2370_l32.pth（诗歌剧 v4 专属微调权重）
  - 音色清单.json（音色 id / 显示名 / 参考音频 / 参考文本 / 语言 / 专属端口）
  - 许可说明.txt（明确哪些音色可自由分享、哪些仅限个人研究）

注意：本脚本不打包 18GB 整合包本体（那是有 MIT 许可的官方包，别人自行从
ModelScope/HuggingFace 下载），也不打包 Kokoro（有官方直链，走下载管理器）。
"""
import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "ai-voice", "GPT-SoVITS-v5", "GPT-SoVITS-v5-20261006")
OUT = os.path.join(HERE, "音色资产包.zip")

# 音色注册表：与 tts/tts_server.py 的 GPT_VOICES 保持一致
VOICES = [
    {"id": "gpt_dafeiyu", "name": "大肥鱼·甜美女声", "ref": "refs/cn_dafeiyu.wav",
     "prompt": "什么嘛，这么简单的事情，你居然专门跑来问我。", "lang": "zh", "port": None,
     "kind": "零样本克隆", "source": "魔搭 sirmn6/da-fei-yu-gpt-sovits（公开模型社区素材）"},
    {"id": "gpt_cn_manbo", "name": "曼波·中文口播", "ref": "refs/cn_manbo.wav",
     "prompt": "终于吃到北京烤鸭的兄弟们", "lang": "zh", "port": None,
     "kind": "零样本克隆", "source": "B站「曼波」角色语音衍生（赛马娘角色，仅限个人研究）"},
    {"id": "gpt_bili_yunxi", "name": "B站·云希风解说男声", "ref": "refs/cn_male_steady.wav",
     "prompt": "安徽六岁女童被伤案告破女童母亲及同居男子被拘", "lang": "zh", "port": None,
     "kind": "零样本克隆（本地近似版）", "source": "AISHELL-3 开源普通话男声，不冒充官方原声"},
    {"id": "gpt_wushi", "name": "巫师财经·解说男声", "ref": "refs/cn_wushi.wav",
     "prompt": "很多脏事儿，在东南亚，执法者是会亲自下场参与这门生意的，这为后面他的布局买下了伏笔。",
     "lang": "zh", "port": None,
     "kind": "零样本克隆", "source": "用户提供参考音频（真人主播声线，仅限个人研究，请勿公开分发）"},
    {"id": "gpt_shijuju", "name": "诗歌剧·v4微调模型", "ref": "refs/cn_shijuju.wav",
     "prompt": "有些人见了面也不知该说些什么。", "lang": "zh", "port": 9883,
     "kind": "v4 LoRA 微调（有权重）", "source": "赛马娘游戏角色语音微调，仅限个人研究",
     "weights": ["weights_shijuju/诗歌剧-e15.ckpt", "weights_shijuju/诗歌剧_e6_s2370_l32.pth"]},
]

LICENSE_TXT = """音色资产许可说明
================
本包内的参考音频与权重是作者本地 AI 朗读实际使用的音色资产，仅供个人研究、学习与本地使用。

可相对自由分享的通用音色：
  - 大肥鱼：魔搭公开模型社区素材（请自行核对原许可）
  - 云希风：AISHELL-3 开源普通话数据集克隆的"本地近似声线"，不冒充任何官方原声

仅限个人研究、请勿公开再分发的音色（涉及第三方角色/真人声线）：
  - 曼波、诗歌剧：赛马娘游戏角色语音衍生，受 VOICE_ASSETS_LICENSE.md 限制
  - 巫师财经：真人财经主播声线，未经授权不得公开克隆/再分发

GPT-SoVITS 整合包代码为 MIT 许可（RVC-Boss 2024），但不覆盖上述权重与音色资产。

作者打包此文件只为方便自己在多台设备间复现音色；是否对外分发由作者自行决定并承担相应责任。
"""


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.1f %s" % (n, u)
        n /= 1024
    return "%.1f GB" % n


def main():
    if not os.path.isdir(PKG):
        print("找不到整合包目录：", PKG)
        print("请确认 ai-voice/GPT-SoVITS-v5/GPT-SoVITS-v5-20261006 存在。")
        return 1

    # 收集要打包的文件：音色参考音频 + 诗歌剧权重
    files = []
    missing = []
    for v in VOICES:
        files.append(v["ref"])
        for w in v.get("weights", []):
            files.append(w)

    print("=== 打包音色资产 ===")
    print("整合包：", PKG)
    total = 0
    added = []
    for rel in files:
        src = os.path.join(PKG, rel.replace("/", os.sep))
        if not os.path.isfile(src):
            missing.append(rel)
            print("  [缺失]", rel)
            continue
        sz = os.path.getsize(src)
        total += sz
        added.append((rel, src))
        print("  [OK] %-42s %s" % (rel, human(sz)))

    if missing:
        print("\n有 %d 个文件缺失，请确认后再打包。缺失：" % len(missing))
        for m in missing:
            print("  -", m)
        # 缺文件不硬失败：仍打包已存在的，但要提示（别人会缺音色）
    print("\n共 %d 个文件，合计 %s" % (len(added), human(total)))

    # 写音色清单与许可
    manifest = {
        "_说明": "GPT 音色注册表，与 tts/tts_server.py 的 GPT_VOICES 一致。装配后自动校验。",
        "version": 1,
        "package_root": "GPT-SoVITS-v5-20261006",
        "voices": VOICES,
    }
    tmp_dir = os.path.join(HERE, "_pack_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    mpath = os.path.join(tmp_dir, "音色清单.json")
    lpath = os.path.join(tmp_dir, "许可说明.txt")
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    with open(lpath, "w", encoding="utf-8") as f:
        f.write(LICENSE_TXT)

    # 打 zip：文件在包内保持相对整合包根目录的路径
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel, src in added:
            z.write(src, rel)
        z.write(mpath, "音色清单.json")
        z.write(lpath, "许可说明.txt")

    print("\n已生成：", OUT)
    print("大小：", human(os.path.getsize(OUT)))
    print("\n下一步：把 音色资产包.zip 传到任意网盘/直链，把直链填进")
    print("「模型下载/任务清单.json」的 voicepack 任务 url，别人即可下载并自动装配。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

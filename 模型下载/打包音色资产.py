#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把自己电脑上正在用的 GPT 音色资产打成一个可分发的 zip 包。

使用者（作者）在自己电脑上运行本脚本，把"下载完就能复现全部音色"所需的
参考音频、专属权重、音色清单打包成 音色资产包.zip。别人用「下载管理器」
下载这个包（放到任意网盘/直链），解压后即可自动装配出与作者一致的音色。

打包内容（相对整合包根目录）：
  - refs/*.wav / refs/voices/<音色id>/ 下全部参考音频与清单
  - GPT_weights_v2 / SoVITS_weights_v2 的零样本底座权重
  - weights_<音色>/ 下各微调音色的 ckpt + pth
  - 音色清单.json（音色 id / 显示名 / 参考音频 / 参考文本 / 语言 / 专属端口）
  - 许可说明.txt（明确哪些音色可自由分享、哪些仅限个人研究）

注意：本脚本不打包 22GB 左右的 GPT-SoVITS 整合包本体（第三方 MIT 包，别人
自行从 ModelScope/HuggingFace 下载）。当前全部音色资产约 4.8GB，单文件超过
GitHub Release 2GiB 上限，必须走网盘/对象存储直链或拆包。
"""
import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "ai-voice", "GPT-SoVITS-v5", "GPT-SoVITS-v5-20261006")
OUT = os.path.join(HERE, "音色资产包.zip")

# 零样本底座：所有未走专属端口的音色共用
BASE_WEIGHTS = [
    "GPT_weights_v2/uma-AIO-GPT-v2-e100.ckpt",
    "SoVITS_weights_v2/uma-AIO-SoViTS-v2_e20_s8300.pth",
]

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
    {"id": "gpt_xiangzi", "name": "丰川祥子（白祥）·v2ProPlus", "ref": "refs/cn_xiangzi.wav",
     "prompt": "あなたと空を見上げるのは、いつも夏でしたわね。", "lang": "ja", "port": 9886,
     "kind": "v2ProPlus 微调（有权重）", "source": "用户提供的角色微调模型，仅限个人研究",
     "weights": ["weights_xiangzi/xiangzi-e15.ckpt", "weights_xiangzi/xiangzi_e6_s2370_l32.pth"]},
    {"id": "gpt_uhika", "name": "三角初华·v2ProPlus", "ref": "refs/cn_uhika.wav",
     "prompt": "ういかは、ひとりで食べるには少し多めのお菓子をつかんで。", "lang": "ja", "port": 9887,
     "kind": "v2ProPlus 微调（有权重）", "source": "用户提供的角色微调模型，仅限个人研究",
     "weights": ["weights_uhika/uhika-e15.ckpt", "weights_uhika/uhika_e6_s2370_l32.pth"]},
    {"id": "gpt_ano_v2pp", "name": "千早爱音·v2pp微调", "ref": "refs/gpt_ano_v2pp/ref_01.wav",
     "prompt": "だから朝の時間を大切にして、１日をもっと充実させるんだ！どう、いいと思わない？",
     "lang": "ja", "port": 9889, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_ano_v2pp/MyGO_千早爱音_v2pp.ckpt", "weights_ano_v2pp/MyGO_千早爱音_v2pp.pth"]},
    {"id": "gpt_kuro_xiangzi", "name": "丰川祥子（黑祥）·v2pp微调", "ref": "refs/gpt_kuro_xiangzi/ref_01.wav",
     "prompt": "今後は発言にプロとしての自覚をお持ちになって", "lang": "ja", "port": 9894,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_kuro_xiangzi/Mujica_豊川祥子_黒_v2pp.ckpt", "weights_kuro_xiangzi/Mujica_豊川祥子_黒_v2pp.pth"]},
    {"id": "gpt_mortis", "name": "墨提斯·v2pp微调", "ref": "refs/gpt_mortis/ref_01.wav",
     "prompt": "なんで？解散なんて話になってなかったじゃない、どうしてそうなるの？", "lang": "ja", "port": 9899,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_mortis/Mujica_Mortis_v2pp.ckpt", "weights_mortis/Mujica_Mortis_v2pp.pth"]},
    {"id": "gpt_mutsumi", "name": "若叶睦·v2pp微调", "ref": "refs/gpt_mutsumi/ref_01.wav",
     "prompt": "そよたちのライブの日なら会えると思う", "lang": "ja", "port": 9895,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_mutsumi/Mujica_若葉睦_v2pp.ckpt", "weights_mutsumi/Mujica_若葉睦_v2pp.pth"]},
    {"id": "gpt_nina", "name": "井芹仁菜·v2pp微调", "ref": "refs/gpt_nina/ref_01.wav",
     "prompt": "ただし、お酒を控えること、次のライブまでビールは1日1本までとします", "lang": "ja", "port": 9893,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_nina/刺团_仁菜_v2pp.ckpt", "weights_nina/刺团_仁菜_v2pp.pth"]},
    {"id": "gpt_nyamu_angry", "name": "喵梦（哈气）·v2pp微调", "ref": "refs/gpt_nyamu_angry/ref_01.wav",
     "prompt": "みんなあべむじかのライブを楽しみに一生懸命働いたり、お小遣いためて来てくれてんのに、裏切る気？",
     "lang": "ja", "port": 9898, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_nyamu_angry/Mujica_祐天寺若麥_哈气_v2pp.ckpt", "weights_nyamu_angry/Mujica_祐天寺若麥_哈气_v2pp.pth"]},
    {"id": "gpt_nyamu_cute", "name": "喵梦（乖猫）·v2pp微调", "ref": "refs/gpt_nyamu_cute/ref_01.wav",
     "prompt": "そんなおびえないでよ。あたし、ムーコと仲良くなりたいんだ", "lang": "ja", "port": 9897,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_nyamu_cute/Mujica_祐天寺若麥_乖猫_v2pp.ckpt", "weights_nyamu_cute/Mujica_祐天寺若麥_乖猫_v2pp.pth"]},
    {"id": "gpt_ran", "name": "要乐奈·v2pp微调", "ref": "refs/gpt_ran/ref_01.wav",
     "prompt": "りっきーも、わたしも。欲しいもの、一緒だから", "lang": "ja", "port": 9890,
     "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_ran/MyGO_要乐奈_v2pp.ckpt", "weights_ran/MyGO_要乐奈_v2pp.pth"]},
    {"id": "gpt_soyo", "name": "长崎素世·v2pp微调", "ref": "refs/gpt_soyo/ref_01.wav",
     "prompt": "なんていうか、いつもむき出しでしょう？祥ちゃんは、燈ちゃんの叫びだって言ってたけど……",
     "lang": "ja", "port": 9892, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_soyo/MyGO_长崎素世_v2pp.ckpt", "weights_soyo/MyGO_长崎素世_v2pp.pth"]},
    {"id": "gpt_soyo_clip", "name": "长崎素世（夹）·v2pp微调", "ref": "refs/gpt_soyo_clip/ref_01.wav",
     "prompt": "えっと……部屋、間違えてない？この時間は私たちが予約してたと思うんだけど……",
     "lang": "ja", "port": 9891, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_soyo_clip/MyGO_长崎素世_夹_v2pp.ckpt", "weights_soyo_clip/MyGO_长崎素世_夹_v2pp.pth"]},
    {"id": "gpt_tomori_v2pp", "name": "高松灯·v2pp微调", "ref": "refs/gpt_tomori_v2pp/ref_01.wav",
     "prompt": "今日は……楽奈ちゃんが、来てくれました。……それから、そよちゃんとお喋り、しました",
     "lang": "ja", "port": 9888, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_tomori_v2pp/MyGO_高松灯_v2pp.ckpt", "weights_tomori_v2pp/MyGO_高松灯_v2pp.pth"]},
    {"id": "gpt_umiri", "name": "八幡海铃·v2pp微调", "ref": "refs/gpt_umiri/ref_01.wav",
     "prompt": "世界観という意味では、若葉さんが独自のアプローチでの表現に、成功しているのではないでしょうか",
     "lang": "ja", "port": 9896, "kind": "v2pp 微调（有权重）", "source": "角色微调模型，仅限个人研究",
     "weights": ["weights_umiri/Mujica_八幡海鈴_v2pp.ckpt", "weights_umiri/Mujica_八幡海鈴_v2pp.pth"]},
]

LICENSE_TXT = """音色资产许可说明
================
本包内的参考音频与权重是作者本地 AI 朗读实际使用的音色资产，仅供个人研究、学习与本地使用。

可相对自由分享的通用音色：
  - 大肥鱼：魔搭公开模型社区素材（请自行核对原许可）
  - 云希风：AISHELL-3 开源普通话数据集克隆的"本地近似声线"，不冒充任何官方原声

仅限个人研究、请勿公开再分发的音色（涉及第三方角色/真人声线）：
  - 曼波、诗歌剧、白祥、初华以及全部 v2pp 角色：游戏/动画角色语音衍生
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

    # 收集要打包的文件：音色参考音频 + 参考音频池 + 微调权重 + 零样本底座
    files = list(BASE_WEIGHTS)
    for v in VOICES:
        # v2pp 音色的内置 ref 只是回退路径，真正用的是 refs/voices/<id>/ 里的清单；
        # 回退文件在作者机上不存在，跳过以免每次打包都报缺失。
        if os.path.isfile(os.path.join(PKG, v["ref"].replace("/", os.sep))):
            files.append(v["ref"])
        files.extend(v.get("weights", []))
        pool = os.path.join(PKG, "refs", "voices", v["id"])
        if os.path.isdir(pool):
            for root, _dirs, names in os.walk(pool):
                for name in names:
                    files.append(os.path.relpath(os.path.join(root, name), PKG).replace(os.sep, "/"))
    # 去重且保序
    files = list(dict.fromkeys(files))

    print("=== 打包音色资产 ===")
    print("整合包：", PKG)
    total = 0
    added = []
    missing = []
    for rel in files:
        src = os.path.join(PKG, rel.replace("/", os.sep))
        if not os.path.isfile(src):
            missing.append(rel)
            print("  [缺失]", rel)
            continue
        sz = os.path.getsize(src)
        total += sz
        added.append((rel, src))
        print("  [OK] %-58s %s" % (rel, human(sz)))

    if missing:
        print("\n有 %d 个文件缺失；仍打包已存在的，但对应音色会不完整。" % len(missing))

    print("\n共 %d 个文件，合计 %s" % (len(added), human(total)))

    manifest = {
        "_说明": "GPT 音色注册表，与 tts/tts_server.py 的 GPT_VOICES 一致。装配后自动校验。",
        "version": 2,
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

    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for rel, src in added:
            z.write(src, rel)
        z.write(mpath, "音色清单.json")
        z.write(lpath, "许可说明.txt")

    print("\n已生成：", OUT)
    print("大小：", human(os.path.getsize(OUT)))
    print("\n下一步：把 音色资产包.zip 传到网盘/对象存储拿直链，填进")
    print("「模型下载/任务清单.json」的 voicepack 任务 url，别人即可下载并自动装配。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

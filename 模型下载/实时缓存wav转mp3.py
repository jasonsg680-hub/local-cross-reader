#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把实时合成缓存里的散装 wav 转成 64k mp3，省约 90% 空间。

- 只处理 cache 根目录下 gpt_*.wav 与 32 位 hash.wav（实时合成结果），
  不碰 cache/prebuilt/（那是用户成果）与其他文件。
- 转成功、校验 mp3 有效后才删原 wav；失败保留原 wav，下次可重跑。
- 文件名 hash 不变（只换扩展名），服务端缓存命中逻辑无需改动。
- ffmpeg 全程无窗口。支持 --dry-run 预览、--limit N 限量。
"""
import os
import sys
import shutil
import subprocess
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE_DIRS = [
    os.path.join(ROOT, "dist", "windows", "tts", "cache"),
    os.path.join(ROOT, "tts", "cache"),
]

IS_NT = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_NT else 0


def hidden_startupinfo():
    if not IS_NT:
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return si


def looks_wav(data):
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def looks_mp3(data):
    return (data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
            or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0))


def is_realtime_cache(name):
    low = name.lower()
    if not low.endswith(".wav"):
        return False
    stem = low[:-4]
    if stem.startswith("gpt_"):
        return True
    # 旧版散装缓存：<32位hash>.wav 或 manbo_<32位hash>.wav（历史文件仍要能转换）
    core = stem[6:] if stem.startswith("manbo_") else stem
    return len(core) == 32 and all(c in "0123456789abcdef" for c in core)


def convert(ff, wav_path, dry=False):
    mp3_path = os.path.splitext(wav_path)[0] + ".mp3"
    if os.path.exists(mp3_path) and os.path.getsize(mp3_path) > 1000:
        return "skip_exists", 0, 0
    size_wav = os.path.getsize(wav_path)
    if dry:
        return "dry", size_wav, 0
    tmp_out = mp3_path[:-4] + ".tmp.mp3"  # 结尾必须是 .mp3，否则 ffmpeg 推断不出格式
    cmd = [ff, "-y", "-loglevel", "error", "-i", wav_path,
           "-vn", "-ac", "1", "-ar", "24000", "-codec:a", "libmp3lame",
           "-b:a", "64k", tmp_out]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=120, creationflags=NO_WINDOW, startupinfo=hidden_startupinfo())
        if not os.path.exists(tmp_out) or os.path.getsize(tmp_out) <= 1000:
            return "fail_encode", size_wav, 0
        with open(tmp_out, "rb") as f:
            head = f.read(4)
        if not looks_mp3(head):
            os.remove(tmp_out)
            return "fail_verify", size_wav, 0
        os.replace(tmp_out, mp3_path)
        size_mp3 = os.path.getsize(mp3_path)
        os.remove(wav_path)
        return "ok", size_wav, size_mp3
    except Exception as e:
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
        except OSError:
            pass
        return "fail:" + str(e)[:40], size_wav, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    ff = shutil.which("ffmpeg")
    if not ff and not args.dry_run:
        print("找不到 ffmpeg，退出")
        sys.exit(1)

    stats = {}
    saved = 0
    done = 0
    for cache in CACHE_DIRS:
        if not os.path.isdir(cache):
            continue
        for name in sorted(os.listdir(cache)):
            if not is_realtime_cache(name):
                continue
            if args.limit and done >= args.limit:
                break
            p = os.path.join(cache, name)
            if not os.path.isfile(p):
                continue
            status, wav_size, mp3_size = convert(ff, p, args.dry_run)
            stats[status] = stats.get(status, 0) + 1
            saved += (wav_size - mp3_size)
            done += 1
            if done % 200 == 0:
                print("已处理 %d 个，省 %.1f MB" % (done, saved / 1048576))
        if args.limit and done >= args.limit:
            break

    print("完成：%d 个" % done)
    for k, v in sorted(stats.items()):
        print("  %-16s %d" % (k, v))
    print("节省空间 %.1f MB（%.2f GB）" % (saved / 1048576, saved / 1073741824))


if __name__ == "__main__":
    main()

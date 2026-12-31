# -*- coding: utf-8 -*-
"""MiniMax-H3 本地视频 / 图片生成工作室（深色界面，字体随窗口缩放）"""
import base64
import glob
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
import urllib.request
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = app_dir()
LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
TELA = os.path.join(LOCALAPPDATA, "tela", "bin", "tela.exe")
FFMPEG = os.path.join(LOCALAPPDATA, "tela", "bin", "ffmpeg.exe")
GUIDE_DIR = os.path.join(APP_DIR, "guide")
MODELS = os.path.join(os.path.expanduser("~"), ".tela", "models")
DEFAULT_OUT = os.path.join(APP_DIR, "outputs")
PRESET = "ref2va-int8"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OLLAMA_URL = "http://127.0.0.1:11434"
VLM_MODELS = ["qwen2.5vl:3b", "qwen2.5vl:7b", "qwen2.5vl:32b", "llava:latest", "moondream"]

# tela 的内容寻址缓存不会自动回收：Studio 在启动和每次开始生成前清理一次。
# 规则：非 spill 缓存保留最近 N 天，并把总量压到上限以下；spill 分片只清理超过 N 小时未更新的文件。
TELA_CACHE_MAX_MB = 400
TELA_CACHE_MAX_AGE_DAYS = 7
TELA_SPILL_MAX_AGE_HOURS = 24
TELA_CACHE_SUBDIRS = ("prompts", "sheet", "sheets", "guide", "guides", "sound", "sounds")


def cleanup_tela_cache(log=None):
    """清理 tela 缓存（prompts/sheet/guide/sound 等 + 过期 spill 分片）。
    返回 {"removed": 文件数, "freed_mb": 释放MB, "kept_mb": 清理后MB}。任何删除失败都跳过，不影响程序。"""
    root = os.environ.get("TELA_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "tela")
    if not os.path.isdir(root):
        return {"removed": 0, "freed_mb": 0.0, "kept_mb": 0.0}
    try:
        max_mb = float(os.environ.get("TELA_CACHE_MAX_MB", TELA_CACHE_MAX_MB))
    except Exception:
        max_mb = float(TELA_CACHE_MAX_MB)
    try:
        max_days = float(os.environ.get("TELA_CACHE_MAX_AGE_DAYS", TELA_CACHE_MAX_AGE_DAYS))
    except Exception:
        max_days = float(TELA_CACHE_MAX_AGE_DAYS)
    now = time.time()
    cutoff_age = now - max(0.0, max_days) * 86400.0
    removed = 0
    freed = 0

    def _rm(path):
        nonlocal removed, freed
        try:
            sz = os.path.getsize(path)
            os.remove(path)
            removed += 1
            freed += sz
        except Exception:
            pass

    for sub in TELA_CACHE_SUBDIRS:
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        files = []
        for dp, _dn, fn in os.walk(d):
            for name in fn:
                p = os.path.join(dp, name)
                try:
                    files.append((os.path.getmtime(p), os.path.getsize(p), p))
                except Exception:
                    pass
        # 1) 超过保留天数的旧条目
        remain = []
        for mtime, size, p in files:
            if mtime < cutoff_age:
                _rm(p)
            else:
                remain.append((mtime, size, p))
        # 2) 总量超过上限时按最久未使用（mtime）淘汰
        limit = max(1.0, max_mb) * 1024.0 * 1024.0
        total = sum(s for _m, s, _p in remain)
        if total > limit:
            remain.sort(key=lambda x: x[0])
            for mtime, size, p in remain:
                if total <= limit:
                    break
                _rm(p)
                total -= size

    # 3) spill：正常结束会自动清空；异常中断残留的分片只清理 24 小时前的文件
    spill = os.path.join(root, "spill")
    if os.path.isdir(spill):
        spill_cut = now - max(1.0, float(TELA_SPILL_MAX_AGE_HOURS)) * 3600.0
        for dp, _dn, fn in os.walk(spill, topdown=False):
            for name in fn:
                p = os.path.join(dp, name)
                try:
                    if os.path.getmtime(p) < spill_cut:
                        _rm(p)
                except Exception:
                    pass
            for name in _dn:
                p = os.path.join(dp, name)
                try:
                    if os.path.isdir(p) and not os.listdir(p):
                        os.rmdir(p)
                except Exception:
                    pass

    kept = 0
    for sub in ("prompts", "sheet", "sheets", "guide", "guides", "sound", "sounds"):
        d = os.path.join(root, sub)
        if os.path.isdir(d):
            for dp, _dn, fn in os.walk(d):
                for name in fn:
                    try:
                        kept += os.path.getsize(os.path.join(dp, name))
                    except Exception:
                        pass
    res = {"removed": removed, "freed_mb": freed / 1048576.0, "kept_mb": kept / 1048576.0}
    if log and removed:
        try:
            log("tela 缓存自动清理：删除 %d 个旧文件，释放 %.1f MB（保留最近 %.0f 天，上限 %.0f MB）" %
                (removed, res["freed_mb"], max_days, max_mb))
        except Exception:
            pass
    return res

# tela 要求输出宽高均为 32 的正整数倍；以下均为合法尺寸。
# 前 12 个为横屏（含 2048x1152 / 2048x1088 / 2560x1440 的 2K 档），
# 其后为竖屏与方形；2K/高分辨率在 8GB 显存下建议仅用于单帧图片（视频会非常慢，可能显存不足）。
SIZES = [
    "512x288", "640x352", "736x416", "864x480", "960x544", "1024x576",
    "1280x736", "1600x896", "1920x1088", "2048x1088", "2048x1152", "2560x1440",
    "576x1024", "736x1280", "896x1600", "1088x1920", "1152x2048", "1440x2560",
    "1024x1024", "1536x1536",
]
# MiniMax-H3 输出帧率 24fps，合法帧数只有 17k+5 档位
DURATIONS = [
    ("0.9 秒", "22"),
    ("1.6 秒", "39"),
    ("2.3 秒", "56"),
    ("3.0 秒", "73"),
    ("3.8 秒", "90"),
    ("4.5 秒", "107"),
    ("5.2 秒", "124"),
    ("5.9 秒", "141"),
    ("8.0 秒", "192"),
    ("10.1 秒", "243"),
    ("15.1 秒", "362"),
    ("27.1 秒", "651"),
    ("33.5 秒", "804"),
    ("44.8 秒", "1076"),
    ("56.2 秒", "1348"),
    ("60.4 秒", "1450"),
]
DUR_LABELS = [d[0] for d in DURATIONS]
FRAME_BY_LABEL = dict(DURATIONS)
# 显存档位：(界面标签, 参数)。低档位会降低 --vram-budget、关闭 codec 预载、
# 把 refiner 放主机内存，并在超过窗口帧数时自动分窗（长视频常量显存路径）。
VRAM_PROFILES = [
    ("自动（推荐）", {"budget": "auto", "low": False, "win": 124, "win_min": 192}),
    ("省显存 6 GB", {"budget": "6gb", "low": True, "win": 90, "win_min": 90}),
    ("极省显存 4 GB", {"budget": "4gb", "low": True, "win": 56, "win_min": 56}),
    ("均衡 8 GB", {"budget": "8gb", "low": False, "win": 124, "win_min": 192}),
    ("高显存 12 GB", {"budget": "12gb", "low": False, "win": 124, "win_min": 192}),
    ("高显存 16 GB", {"budget": "16gb", "low": False, "win": 124, "win_min": 192}),
]
VRAM_BY_LABEL = dict(VRAM_PROFILES)
LONG_SEG_LABELS = ["3.0 秒", "5.2 秒", "8.0 秒", "10.1 秒"]


def plan_long_segments(total_frames, seg_frames):
    """把总帧数拆成若干 17k+5 的合法段帧数，尽量均匀并贴近总时长。"""
    total_frames = max(1, int(total_frames))
    seg_frames = max(39, int(seg_frames))
    if total_frames <= seg_frames:
        return [total_frames]
    choices = [17 * k + 5 for k in range(2, 39)]  # 39 .. 651
    choices = [f for f in choices if f <= seg_frames] or [39]
    n = max(2, int(math.ceil(total_frames / float(seg_frames))))
    parts = []
    remaining = total_frames
    for left in range(n, 1, -1):
        target = remaining / float(left)
        best = min(choices, key=lambda f: abs(f - target))
        while best > remaining - 39 * (left - 1):
            idx = choices.index(best)
            if idx == 0:
                break
            best = choices[idx - 1]
        parts.append(best)
        remaining -= best
    last = min(choices, key=lambda f: abs(f - remaining))
    parts.append(last)
    return parts


AUDIO = ["generate", "none", "forced", "sing（唱词）"]
AUDIO_SING = "sing（唱词）"
MODES = ["视频 (.mp4)", "图片 (.png)"]
CHAR_NONE = "（不使用角色预设）"
UI_FONT = "Microsoft YaHei UI"
UI_FONT_MONO = "Consolas"

BG = "#17111a"
CARD = "#241b26"
CARD2 = "#332638"
FIELD = "#1c141f"
BORDER = "#4d3952"
TEXT = "#f7efe4"
MUTED = "#c6b3ad"
ACCENT = "#f0a45c"
ACCENT_HOVER = "#ffc07c"
DANGER = "#ff7c8e"
OK = "#8fd6a4"

MODEL_NEEDS = [
    ("DiT", r"diffusion_models\minimax_h3_ref2va_pruned_int8_convrot.safetensors", 20970379616),
    ("TextEnc", r"text_encoders\qwen3vl_32b_minimax_h3_int8_convrot.safetensors", 27141342152),
    ("LoRA", r"loras\pika_h3_flex_ref2va_v1_bf16.safetensors", 1956172304),
    ("VideoVAE", r"vae\minimax_h3_video_vae_int8_convrot.safetensors", 2811065184),
    ("AudioVAE", r"vae\minimax_h3_audio_vae_fp32.safetensors", 605254808),
]

DEFAULT_PROMPT = (
    "A cinematic close-up of a red maple leaf slowly drifting down onto a calm pond "
    "at golden hour, gentle ripples spreading outward, warm sunlight filtering through, "
    "shallow depth of field, 35mm film look, soft ambient nature sound."
)

# 素材库（本地库 + 在线导入）
LIB_DIR = os.path.join(APP_DIR, "library")
LIB_IMAGES = os.path.join(LIB_DIR, "images")
LIB_PROMPTS = os.path.join(LIB_DIR, "prompts.json")
IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
VOICE_EXTS = (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac")

# 知识库（动作 / 神态 / 舞蹈 / 人体结构）：提示词检索增强，不是模型权重训练
KB_DIR = os.path.join(LIB_DIR, "knowledge")
KB_IMAGES = os.path.join(KB_DIR, "images")
KB_CATS = [("动作库", "actions"), ("神态库", "expressions"), ("舞蹈库", "dances"),
           ("运镜库", "camera"), ("方向库", "directions"), ("人体结构", "anatomy"),
           ("审美库", "aesthetics"), ("风格库", "styles")]


def kb_load(cat):
    p = os.path.join(KB_DIR, cat + ".json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def kb_save(cat, items):
    os.makedirs(KB_DIR, exist_ok=True)
    p = os.path.join(KB_DIR, cat + ".json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)


def kb_find_hits(text):
    """在用户提示词里按名称/别名命中动作库、神态库条目。"""
    if not text:
        return []
    low = text.lower()
    hits = []
    for _label, cat in KB_CATS:
        for it in kb_load(cat):
            name = str(it.get("name") or "").strip()
            keys = [name] + [str(a).strip() for a in (it.get("aliases") or []) if str(a).strip()]
            matched = ""
            for k in keys:
                if not k:
                    continue
                if k.isascii():
                    if k.lower() in low:
                        matched = k
                        break
                elif k in text:
                    matched = k
                    break
            if matched:
                hits.append((cat, it, matched))
    return hits


def kb_apply(text, include_core=True):
    """返回 (追加了命中条目细化描写的新文本, 命中列表)。"""
    hits = kb_find_hits(text) if text else []
    aes_items = kb_load("aesthetics")
    auto_core = [it for it in aes_items if it.get("auto_always")] if include_core else []
    if not hits and not auto_core:
        return text, []
    seen = set()
    extra = []
    for _cat, it, _m in hits:
        if _cat == "aesthetics":
            continue  # 审美库单独处理：通用通则必带，关键词条目限制数量，避免堆砌
        nm = str(it.get("name") or "")
        if nm in seen:
            continue
        seen.add(nm)
        detail = str(it.get("detail") or "").strip()
        if detail:
            extra.append(detail)
    # 动作/舞蹈命中时自动追加「人体结构 · 全身动力链通则」，让模型按人体牵连关系生成动作
    cats_hit = {c for c, _it, _m in hits}
    if ("actions" in cats_hit or "dances" in cats_hit) and "anatomy" not in cats_hit:
        for it in kb_load("anatomy"):
            nm = str(it.get("name") or "")
            if not it.get("auto_with_actions") or nm in seen:
                continue
            detail = str(it.get("detail") or "").strip()
            if detail:
                seen.add(nm)
                extra.append(detail)
    # 舞蹈命中时自动追加「舞蹈连贯性通则」，避免一个动作接一个动作的摆拍与动作间站定
    has_flow_item = any(str(it.get("name") or "") == "舞蹈连贯性通则" for _c, it, _m in hits)
    if "dances" in cats_hit and not has_flow_item:
        flow = ("【舞蹈连贯性通则】整段舞蹈必须一气呵成、连续流动，不能把每个动作拆成独立定格来展示："
                "每个动作的结束姿态要立刻成为下一个动作的起势或蓄力，重心持续在两脚间转移，"
                "膝盖保持弹性，脚步不并拢站定，手臂的路线不断开；用过渡步、重心转移、躯干 wave/rolling、"
                "手臂弧线、呼吸与上身带动把动作连起来，任何时刻都不要回到笔直静止的站姿或停下来摆拍；"
                "肩、胸、腰、胯与腿的动势互相牵引，衣摆随惯性连续摆动；镜头在一个连续镜头内自然跟随，"
                "不切镜、不重置动作。")
        if "__dance_flow__" not in seen:
            seen.add("__dance_flow__")
            extra.append(flow)
    # 审美库自动加载：通用审美通则始终追加；命中关键词的审美条目最多追加 2 条（普通人无需写专业术语）
    aes_hits = [it for c, it, _m in hits if c == "aesthetics" and not it.get("auto_always")]
    aes_selected = []
    aes_cond_count = 0
    for it in auto_core + aes_hits:
        nm = str(it.get("name") or "")
        if nm in seen:
            continue
        if not it.get("auto_always"):
            if aes_cond_count >= 2:
                continue
            aes_cond_count += 1
        seen.add(nm)
        detail = str(it.get("detail") or "").strip()
        if detail and detail not in text:
            aes_selected.append(it)
            extra.append(detail)
    # 让界面“知识库已命中”只显示实际追加的审美条目和自动加载的审美通则
    selected_aes_names = {str(it.get("name") or "") for it in aes_selected}
    out_hits = [h for h in hits if h[0] != "aesthetics" or str(h[1].get("name") or "") in selected_aes_names]
    for it in auto_core:
        if not any(c == "aesthetics" and i is it for c, i, _m in out_hits):
            out_hits.append(("aesthetics", it, "auto"))
    if not extra:
        return text, out_hits
    return (text + "\n" + "\n".join(extra)).strip(), out_hits


# ---------- 场景与方向自动推理（场景记忆 / 屏幕方向 / 180°轴线 / 运镜意图） ----------
_SCENE_PATTERNS = [
    (r"雪夜|大雪纷飞(?:的)?(?:夜|夜晚)?|snowy night|snow at night", "snowy night"),
    (r"大雪|飘雪|下雪|雪花|落雪|大雪纷飞|falling snow|snowflakes|snowfall", "falling snow"),
    (r"雪地|积雪|白雪覆盖|被雪覆盖|snow[- ]covered|snowy ground|snowbank", "snow-covered ground"),
    (r"无人(?:的)?(?:长街|街道|大街)|空无一人|empty (?:snowy )?(?:street|road)|deserted (?:street|road)", "an empty deserted street"),
    (r"长街|大街|街道|street|road", "a street"),
    (r"小巷|巷子|alley", "an alley"),
    (r"房屋|房子|住宅|楼房|houses?|buildings?", "houses and buildings"),
    (r"路灯|街灯|street ?lamps?|streetlights?", "street lamps"),
    (r"树枝|枯树|树木|林荫|trees?|branches", "trees"),
    (r"围栏|栅栏|栏杆|fence|railing", "railings"),
    (r"台阶|阶梯|steps|stairs", "steps"),
    (r"汽车|车辆|cars?|vehicles?", "parked cars"),
    (r"长椅|bench", "a bench"),
    (r"室内|房间|客厅|卧室|room|indoor|inside", "an indoor room"),
    (r"宫殿|大殿|palace|grand hall", "a grand palace hall"),
    (r"森林|树林|forest|woods", "a forest"),
    (r"海边|海滩|海岸|beach|seaside|seashore", "the seaside"),
    (r"沙漠|desert", "a desert"),
    (r"城市|city|urban", "the city"),
    (r"山谷|山脉|群山|mountains?", "mountains"),
    (r"车站|月台|站台|station|platform", "a station platform"),
    (r"桥|bridge", "a bridge"),
    (r"走廊|过道|corridor|hallway", "a corridor"),
    (r"屋顶|楼顶|rooftop", "a rooftop"),
    (r"舞台|stage", "a stage"),
    (r"夜晚|夜色|深夜|夜里|night|nighttime|midnight", "at night"),
    (r"黄昏|夕阳|日落|dusk|sunset|golden hour", "at dusk / golden hour"),
    (r"清晨|早晨|黎明|dawn|early morning", "in the early morning"),
    (r"正午|白天|daytime|noon|midday", "in daylight"),
]
_PROP_PATTERNS = [
    (r"拐杖|手杖|拄拐|cane|walking stick", "black cane"),
    (r"礼帽|高帽|top hat", "black top hat"),
    (r"围巾|scarf", "long scarf"),
    (r"大衣|长外套|风衣|overcoat|long coat|trench coat", "long coat"),
    (r"手套|gloves?", "gloves"),
    (r"手表|腕表|wristwatch|watch", "wristwatch"),
    (r"雨伞|纸伞|伞|umbrella", "umbrella"),
    (r"灯笼|lantern", "lanterns"),
    (r"刀|剑|长刀|sword|blade", "a sword"),
    (r"枪|手枪|步枪|gun|pistol|rifle", "a gun"),
    (r"手机|phone", "a phone"),
    (r"书|书本|book", "a book"),
    (r"花束|花|flowers?", "flowers"),
]
_LIGHT_PATTERNS = [
    (r"路灯|街灯|street ?lamps?|streetlights?", "warm street lamps"),
    (r"逆光|轮廓光|backlight|rim light", "backlight / rim light"),
    (r"月光|moonlight", "moonlight"),
    (r"阳光|日光|sunlight|sunshine", "sunlight"),
    (r"霓虹|neon", "neon light"),
    (r"烛光|candlelight", "candlelight"),
    (r"聚光灯|spotlight|spot light", "spotlight"),
    (r"火光|firelight|fire glow", "firelight"),
    (r"顶光|侧光|柔和光|soft light|top light|side light", "directional studio light"),
]
_CAMERA_PATTERNS = [
    (r"推镜头|推近|推进|缓推|缓慢推近|dolly in|push in|push-in", "push-in"),
    (r"拉镜头|拉远|后拉|dolly out|pull out|pull-back|pull back", "pull-back"),
    (r"急推|快速推近|snap zoom|crash zoom", "fast push-in / crash zoom"),
    (r"摇镜头|左右摇|左摇|右摇|摇摄|pan(?:ning)?", "horizontal pan"),
    (r"上摇|下摇|俯仰摇|俯摇|仰摇|tilt", "vertical tilt"),
    (r"横移|平移|侧移|滑轨|轨道镜|lateral track|truck shot|slider", "lateral track / slider"),
    (r"跟拍|跟随|跟着|跟镜头|follow shot|tracking shot", "follow shot"),
    (r"环绕|绕拍|弧线绕|围绕.{0,8}(?:转|移动)|orbit|arc shot", "orbit / arc shot"),
    (r"升降|摇臂|升高|升起|上升|crane up|jib|boom up", "crane / jib up"),
    (r"下降|降落|crane down|boom down", "crane down"),
    (r"高角度俯拍|俯拍|俯视|高空俯拍|俯瞰|顶视|top[- ]down|overhead|bird'?s[- ]eye|high[- ]angle", "high-angle overhead view"),
    (r"低角度仰拍|仰拍|低角度|低机位|虫视角|low[- ]angle|worm'?s[- ]eye", "low-angle shot"),
    (r"平视|eye[- ]level", "eye-level shot"),
    (r"特写镜头|特写|大特写|close[- ]?up|extreme close[- ]?up", "close-up"),
    (r"中景|medium shot", "medium shot"),
    (r"近景|medium close[- ]?up", "medium close-up"),
    (r"全景|远景|广角远景|wide shot|full shot|long shot", "wide / full shot"),
    (r"过肩镜头|过肩|越过肩膀|over[- ]the[- ]shoulder|OTS", "over-the-shoulder shot"),
    (r"主观视角|主观镜头|第一人称|POV|point of view", "POV shot"),
    (r"双人镜头|两人同框|two[- ]shot", "two-shot"),
    (r"手持跟拍|手持|handheld", "handheld follow"),
    (r"固定机位|镜头固定|静止镜头|static camera|locked[- ]off", "locked-off static camera"),
    (r"变焦推近|变焦拉远|变焦|zoom in|zoom out", "zoom"),
    (r"焦点转移|跟焦|rack focus|pull focus", "rack focus"),
    (r"荷兰角|倾斜构图|dutch angle|canted angle", "Dutch angle"),
    (r"航拍|无人机|drone shot|aerial shot", "aerial shot"),
    (r"正面视角|正面|front view|front shot", "frontal view"),
    (r"侧面视角|侧面|侧拍|side view|profile shot", "side view"),
    (r"背面视角|背面|背后拍|rear view|back view", "rear view"),
    (r"越肩反打|反打镜头|reverse shot|shot-reverse-shot", "reverse shot"),
    (r"镜面反射|水面倒影|反射镜头|reflection shot", "reflection shot"),
    (r"慢动作|slow motion|slow-mo", "slow motion"),
]
_FACING_PATTERNS = [
    (r"侧背面|侧背|侧后方|three[- ]quarter (?:rear|back)|rear three[- ]quarter", "three-quarter rear view (side-back)"),
    (r"背对镜头|背向镜头|背对|背影|背面镜头|facing away|back to (?:the )?camera|from behind", "back to camera / facing away"),
    (r"面向镜头|面对镜头|正对镜头|朝向镜头|facing (?:the )?camera|toward(?:s)? (?:the )?camera", "facing the camera"),
    (r"侧脸|侧面|侧身|侧颜|side profile|profile view|three[- ]quarter view", "side profile / three-quarter view"),
    (r"朝向左侧|面向左侧|面向左方|转向左侧|facing (?:screen[- ])?left|turned to (?:the )?left", "facing screen-left"),
    (r"朝向右侧|面向右侧|面向右方|转向右侧|facing (?:screen[- ])?right|turned to (?:the )?right", "facing screen-right"),
]
_MOTION_PATTERNS = [
    (r"走向镜头|向镜头走|朝镜头走|走近镜头|walk(?:s|ing)? towards? (?:the )?camera|moving towards? (?:the )?camera", "moving toward the camera"),
    (r"走远|远离镜头|向远处走|走向远处|朝远处走|walk(?:s|ing)? away|moving away from (?:the )?camera", "moving away from the camera"),
    (r"从左(?:往|向|到)右|left[- ]to[- ]right|cross(?:es|ing)? (?:the )?(?:frame|screen) from left to right", "moving left-to-right across the frame"),
    (r"从右(?:往|向|到)左|right[- ]to[- ]left|cross(?:es|ing)? (?:the )?(?:frame|screen) from right to left", "moving right-to-left across the frame"),
    (r"向左(?:走|移动|跑|飘|飞|转身|侧移)|向左侧|move(?:s|ing)? (?:to )?(?:the )?left|screen[- ]left", "moving screen-left"),
    (r"向右(?:走|移动|跑|飘|飞|转身|侧移)|向右侧|move(?:s|ing)? (?:to )?(?:the )?right|screen[- ]right", "moving screen-right"),
    (r"向前(?:走|移动|跑|冲)|move(?:s|ing)? forward", "moving forward"),
    (r"向后(?:退|移动|走)|后退|回退|move(?:s|ing)? back(?:ward)?", "moving backward"),
    (r"向上|升起|上升|ascending|rising|move(?:s|ing)? up", "moving upward"),
    (r"向下|下落|落下|降下|descending|falling|move(?:s|ing)? down", "moving downward"),
]


def _match_labels(text, patterns):
    out = []
    for pat, label in patterns:
        try:
            if re.search(pat, text or "", flags=re.I) and label not in out:
                out.append(label)
        except re.error:
            continue
    return out


def infer_scene_direction(text):
    """从整段/分段提示词中自动推理场景锚点、道具、光线、运镜、朝向与运动方向。"""
    t = (text or "").strip()
    layout = []
    for frag in re.split(r"[，。；;,.!?！？\n]+", t):
        frag = frag.strip()
        if not frag or len(frag) > 80:
            continue
        # 排除镜头/动作句子，只保留空间布局线索（如“街道右侧有一排路灯”）
        if re.search(r"(镜头|相机|机位|运镜|视角|camera|shot|angle)", frag, re.I):
            continue
        if re.search(r"(走向|走过|走到|走近|走向|移动|转身|进入|离开|奔跑|跑|飞出|飞到|飘向|飘落)", frag):
            continue
        if re.search(r"(左|右|两侧|一侧|旁边|旁侧|尽头|远处|前景|背景|上方|下方|中央|中间|身前|身后|脚下|头顶|身旁)", frag):
            if re.search(r"(街|路|房|灯|树|门|窗|墙|桌|椅|台|桥|车|雪|山|海|森|人|身影|舞台|镜|屋|建筑|走廊|栅栏|围栏|地面|天空|雪地|木板|石|光)", frag):
                layout.append(frag)
                if len(layout) >= 3:
                    break
    scene = _match_labels(t, _SCENE_PATTERNS)
    if "an empty deserted street" in scene and "a street" in scene:
        scene.remove("a street")
    return {
        "scene": scene,
        "props": _match_labels(t, _PROP_PATTERNS),
        "light": _match_labels(t, _LIGHT_PATTERNS),
        "camera": _match_labels(t, _CAMERA_PATTERNS),
        "facing": _match_labels(t, _FACING_PATTERNS),
        "motion": _match_labels(t, _MOTION_PATTERNS),
        "layout_cues": layout,
    }


_NEW_SCENE_RE = re.compile(
    r"新场景|场景切换|切换场景|换场景|转到|切换到|切换至|来到|空间转换|转场|"
    r"scene\s+change|new\s+scene|cut\s+to|arrive\s+at|move\s+to|change\s+scene",
    re.I)


def _is_new_scene(text):
    """检测本段是否显式要求切换到新场景/新地点（用于重置场景记忆）。"""
    return bool(_NEW_SCENE_RE.search(text or ""))


def distill_tail_caption(caption):
    """从 VLM 尾帧描述中提取最影响场景记忆/方向的空间信息（<=340 字符）。"""
    c = re.sub(r"\s+", " ", caption or "").strip()
    if not c:
        return ""
    if len(c) <= 340:
        return c
    parts = [p.strip() for p in re.split(r"[.;]\s+", c) if p.strip()]
    keep = [p for p in parts if re.search(
        r"left|right|center|middle|fore|back|facing|toward|away|profile|angle|close|medium|wide|top|low|high|light|lamp|snow|street|house|tree|door|window|watch|cane|hat|coat|scarf|walking|standing|subject|man|character", p, re.I)]
    out = "; ".join(keep[:8]) or c
    return out[:340]


def asset_path(name):
    cands = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands += [
            os.path.join(meipass, "studio", "assets", name),
            os.path.join(meipass, "assets", name),
        ]
    cands += [
        os.path.join(APP_DIR, "studio", "assets", name),
        os.path.join(APP_DIR, "assets", name),
    ]
    for p in cands:
        if os.path.exists(p):
            return p
    return cands[0]


# ---------- 唱词音高：逐字 TTS -> 移调 -> 拼接 guide 音轨 ----------
_LYRIC_SKIP = set(" \t\r\n，。！？、；：,.!?;:\"'“”‘’()（）[]【】—…~～-·")
_NOTE_RE = re.compile(r"^([A-Ga-g])([#b]?)(-?\d)$")
_JIANPU_RE = re.compile(r"^([1-7])(['’]*|[.,]*)$")
_JIANPU_ST = [0, 2, 4, 5, 7, 9, 11]


def tokenize_lyrics(text):
    """台词切成逐字/逐词单位：中文每字一个，英文连续字母算一个词。"""
    tokens = []
    buf = ""
    for ch in text or "":
        if ch in _LYRIC_SKIP:
            if buf:
                tokens.append(buf)
                buf = ""
            continue
        if ch.isascii() and ch.isalnum():
            buf += ch
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
    if buf:
        tokens.append(buf)
    return tokens


def extract_lyrics(prompt):
    out = []
    for m in re.finditer(r"<d>\s*(?:\[[^\]]*\])?\s*(.*?)</d>", prompt or "", re.S):
        s = m.group(1).strip()
        if s:
            out.append(s)
    return "\n".join(out)


def note_to_midi(note):
    s = (note or "").strip()
    if not s:
        raise ValueError("音名为空")
    m = _NOTE_RE.match(s)
    if m:
        base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[m.group(1).upper()]
        acc = 1 if m.group(2) == "#" else (-1 if m.group(2) == "b" else 0)
        return 12 * (int(m.group(3)) + 1) + base + acc
    m = _JIANPU_RE.match(s)
    if m:
        base = _JIANPU_ST[int(m.group(1)) - 1]
        octv = 4
        marks = m.group(2) or ""
        octv += len([c for c in marks if c in "'’"])
        octv -= len([c for c in marks if c == ","])
        return 12 * (octv + 1) + base
    raise ValueError("无法识别的音名：%s（例：C4、D#4、F5，或简谱 1-7）" % note)


def note_to_hz(midi):
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _wav_load(path):
    with wave.open(path, "rb") as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise ValueError("仅支持 16-bit PCM WAV")
    vals = struct.unpack("<%dh" % (len(raw) // 2), raw)
    if ch > 1:
        mono = []
        for i in range(0, len(vals), ch):
            mono.append(sum(vals[i:i + ch]) // ch)
        vals = mono
    return sr, list(vals)


def _decimate(samples, sr, target=8000):
    if sr <= target:
        return samples, sr
    step = max(1, sr // target)
    out = []
    acc = 0
    cnt = 0
    for v in samples:
        acc += v
        cnt += 1
        if cnt == step:
            out.append(acc // cnt)
            acc = 0
            cnt = 0
    return out, sr // step


def _estimate_f0(samples, sr):
    """YIN 基频估计（Hz），返回有声片段的中位数。纯 Python 实现。"""
    if not samples:
        return 0.0
    x, fs = _decimate(samples, sr, 8000)
    n = len(x)
    win = 512
    hop = 256
    if n < win:
        win = n
        hop = max(1, n // 2)
    frames = []
    for st in range(0, n - win + 1, hop):
        f = x[st:st + win]
        e = sum(v * v for v in f)
        frames.append((e, f))
    if not frames:
        return 0.0
    max_e = max(e for e, _ in frames)
    if max_e <= 0:
        return 0.0
    lag_min = max(2, int(fs / 650))
    lag_max = min(win // 2, int(fs / 70))
    if lag_max <= lag_min:
        return 0.0
    vals = []
    for e, f in frames:
        if e < max_e * 0.10:
            continue
        d = [0.0] * (lag_max + 1)
        for tau in range(1, lag_max + 1):
            s = 0.0
            for i in range(win - tau):
                diff = f[i] - f[i + tau]
                s += diff * diff
            d[tau] = s
        cm = [0.0] * (lag_max + 1)
        running = 0.0
        for tau in range(1, lag_max + 1):
            running += d[tau]
            cm[tau] = d[tau] * tau / running if running > 0 else 1.0
        best_tau = None
        for tau in range(lag_min, lag_max + 1):
            if cm[tau] < 0.2:
                while tau + 1 <= lag_max and cm[tau + 1] < cm[tau]:
                    tau += 1
                best_tau = tau
                break
        if best_tau is None:
            best_tau = min(range(lag_min, lag_max + 1), key=lambda t: cm[t])
            if cm[best_tau] > 0.35:
                continue
        tau = float(best_tau)
        if 1 <= best_tau < lag_max:
            a, b, c = cm[best_tau - 1], cm[best_tau], cm[best_tau + 1]
            denom = a - 2 * b + c
            if abs(denom) > 1e-12:
                tau = best_tau + 0.5 * (a - c) / denom
        if tau > 0:
            vals.append(fs / tau)
    if not vals:
        return 0.0
    vals.sort()
    return vals[len(vals) // 2]


def _sapi_synth_many(items, tmpdir, log=None):
    """一次 PowerShell 调用批量合成每个字的 wav。items: [{text, path}]"""
    manifest = []
    for it in items:
        text = it["text"]
        zh = any(ord(c) > 127 for c in text)
        manifest.append({
            "path": os.path.abspath(it["path"]),
            "b64": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "voice": "Microsoft Huihui Desktop" if zh else "Microsoft Zira Desktop",
        })
    mf = os.path.join(tmpdir, "manifest.json")
    with open(mf, "w", encoding="utf-8-sig") as f:
        json.dump(manifest, f, ensure_ascii=True)
    ps_path = os.path.join(tmpdir, "sapi.ps1")
    ps = (
        "$ErrorActionPreference='Stop'\n"
        "Add-Type -AssemblyName System.Speech\n"
        "$items = Get-Content -Raw -Encoding UTF8 '%s' | ConvertFrom-Json\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "$s.Rate = 0; $s.Volume = 100\n"
        "foreach ($it in $items) {\n"
        "  try { $s.SelectVoice([string]$it.voice) } catch {}\n"
        "  $s.SetOutputToWaveFile([string]$it.path)\n"
        "  $txt = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([string]$it.b64))\n"
        "  $s.Speak($txt)\n"
        "}\n"
        "$s.Dispose()\n"
    ) % mf.replace("'", "''")
    with open(ps_path, "w", encoding="utf-8-sig") as f:
        f.write(ps)
    powershell = shutil.which("powershell") or "powershell"
    p = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path],
        creationflags=CREATE_NO_WINDOW, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError("系统 TTS 合成失败：%s" % (p.stderr.strip()[-300:] or p.stdout.strip()[-300:]))


def _sapi_synth_phrase(tokens, tmpdir, log=None):
    """整句 SSML 合成：每个字前插 <mark>，记录每字起止时间（秒）。
    返回 (wav路径, [t0, t1, ..., tn])；失败抛异常。"""
    tokens = [str(t) for t in tokens]
    zh = any(any(ord(c) > 127 for c in t) for t in tokens)
    voice = "Microsoft Huihui Desktop" if zh else "Microsoft Zira Desktop"
    lang = "zh-CN" if zh else "en-US"
    out = os.path.join(tmpdir, "phrase.wav")
    marks = os.path.join(tmpdir, "marks.txt")
    cfg = {
        "voice": voice, "lang": lang, "out": out, "marks": marks,
        "tokens": [base64.b64encode(t.encode("utf-8")).decode("ascii") for t in tokens],
    }
    cf = os.path.join(tmpdir, "phrase.json")
    with open(cf, "w", encoding="utf-8-sig") as f:
        json.dump(cfg, f, ensure_ascii=True)
    ps_path = os.path.join(tmpdir, "sapi_phrase.ps1")
    ps = (
        "$ErrorActionPreference='Stop'\n"
        "Add-Type -AssemblyName System.Speech\n"
        "$cfg = Get-Content -Raw -Encoding UTF8 '%s' | ConvertFrom-Json\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "try { $s.SelectVoice([string]$cfg.voice) } catch {}\n"
        "$s.Rate = 0; $s.Volume = 100\n"
        "$marks = New-Object System.Collections.ArrayList\n"
        "$s.add_BookmarkReached({ param($sender,$e) [void]$marks.Add(([string]$e.Bookmark + ' ' + $e.AudioPosition.TotalSeconds.ToString([System.Globalization.CultureInfo]::InvariantCulture))) })\n"
        "$ssml = '<speak version=\"1.0\" xmlns=\"http://www.w3.org/2001/10/synthesis\" xml:lang=\"' + [string]$cfg.lang + '\">'\n"
        "$i = 0\n"
        "foreach ($t in $cfg.tokens) {\n"
        "  $txt = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([string]$t))\n"
        "  $ssml += '<mark name=\"' + $i + '\"/>' + [System.Security.SecurityElement]::Escape($txt)\n"
        "  $i++\n"
        "}\n"
        "$ssml += '<mark name=\"' + $i + '\"/></speak>'\n"
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)\n"
        "$s.SetOutputToWaveFile([string]$cfg.out, $fmt)\n"
        "$s.SpeakSsml($ssml)\n"
        "$s.SetOutputToNull()\n"
        "$s.Dispose()\n"
        "Set-Content -LiteralPath ([string]$cfg.marks) -Value ($marks -join \"`n\") -Encoding UTF8\n"
    ) % cf.replace("'", "''")
    with open(ps_path, "w", encoding="utf-8-sig") as f:
        f.write(ps)
    powershell = shutil.which("powershell") or "powershell"
    p = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path],
        creationflags=CREATE_NO_WINDOW, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError("整句 TTS 合成失败：%s" % (p.stderr.strip()[-300:] or p.stdout.strip()[-300:]))
    times = [None] * (len(tokens) + 1)
    if os.path.exists(marks):
        with open(marks, "r", encoding="utf-8-sig") as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 2:
                    try:
                        idx = int(parts[0])
                        t = float(parts[1])
                    except ValueError:
                        continue
                    if 0 <= idx <= len(tokens):
                        times[idx] = t
    if any(t is None for t in times):
        raise RuntimeError("整句合成未返回完整的字边界")
    for i in range(len(times) - 1):
        if times[i + 1] <= times[i] + 0.005:
            raise RuntimeError("整句合成的字边界异常")
    if not os.path.exists(out):
        raise RuntimeError("整句合成未生成音频")
    return out, times


def _write_wav(path, samples, sr):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


def _trim_silence(samples, sr, rel=0.015, pad_ms=12):
    if not samples:
        return samples
    peak = max(abs(v) for v in samples)
    if peak <= 0:
        return samples
    th = max(1, int(peak * rel))
    a = 0
    while a < len(samples) and abs(samples[a]) < th:
        a += 1
    b = len(samples) - 1
    while b > a and abs(samples[b]) < th:
        b -= 1
    pad = int(sr * pad_ms / 1000.0)
    a = max(0, a - pad)
    b = min(len(samples) - 1, b + pad)
    return samples[a:b + 1]


def _fade_bytes(data, sr=44100, ms=4):
    """给 16bit 单声道 PCM 首尾加几毫秒淡入淡出，避免拼接爆音。"""
    n = len(data) // 2
    if n < 4:
        return data
    vals = list(struct.unpack("<%dh" % n, data[:n * 2]))
    k = max(1, sr * ms // 1000)
    k = min(k, n // 2)
    for i in range(k):
        g = i / float(k)
        vals[i] = int(vals[i] * g)
        vals[n - 1 - i] = int(vals[n - 1 - i] * g)
    return struct.pack("<%dh" % n, *vals)


def _shift_wav(src, dst, ratio, tempo):
    exe = FFMPEG if os.path.exists(FFMPEG) else (shutil.which("ffmpeg") or "ffmpeg")
    af = "rubberband=pitch=%.6f:tempo=%.6f:formant=preserved:pitchq=quality" % (ratio, tempo)
    p = subprocess.run(
        [exe, "-y", "-v", "error", "-i", src, "-af", af, "-ar", "44100", "-ac", "1",
         "-c:a", "pcm_s16le", dst],
        creationflags=CREATE_NO_WINDOW, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError("ffmpeg 变调失败：%s" % (p.stderr.strip()[-300:],))


def _segment_voiced(samples, sr, rel=0.03, min_gap=0.15, min_len=0.06):
    """按能量把音频切成有声片段（秒）。"""
    win = max(1, int(sr * 0.01))
    rms = []
    for i in range(0, len(samples) - win + 1, win):
        seg = samples[i:i + win]
        rms.append(math.sqrt(sum(v * v for v in seg) / win))
    if not rms:
        return []
    th = max(rms) * rel
    segs = []
    on = False
    a = 0
    for j, r in enumerate(rms):
        if r > th and not on:
            on = True
            a = j
        elif r <= th and on:
            on = False
            segs.append((a, j))
    if on:
        segs.append((a, len(rms)))
    merged = []
    for s in segs:
        if merged and (s[0] - merged[-1][1]) * 0.01 < min_gap:
            merged[-1] = (merged[-1][0], s[1])
        else:
            merged.append(s)
    return [(a * 0.01, b * 0.01) for a, b in merged if (b - a) * 0.01 >= min_len]


def _h3_dub_voice(voice_path, tokens, size, td, log=None):
    """用 tela --dub 让角色音色逐字朗读（每字一个短句），返回 (sr, samples, segments)。"""
    n = len(tokens)
    if n <= 0:
        raise ValueError("没有可朗读的台词")
    need_s = 1.15 * n + 2.0
    k = max(0, int(math.ceil((need_s * 24.0 - 5.0) / 17.0)))
    frames = 17 * k + 5
    try:
        w, h = (int(x) for x in str(size).lower().split("x", 1))
    except Exception:
        w, h = 736, 416
    silent = os.path.join(td, "silent_dub.mp4")
    ff = FFMPEG if os.path.exists(FFMPEG) else (shutil.which("ffmpeg") or "ffmpeg")
    p = subprocess.run(
        [ff, "-y", "-v", "error", "-f", "lavfi", "-i", "color=black:s=%dx%d:r=24" % (w, h),
         "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", silent],
        creationflags=CREATE_NO_WINDOW, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError("创建角色朗读静音底片失败：%s" % ((p.stderr or p.stdout).strip()[-200:]))
    lyrics = "。".join(tokens)
    if lyrics and not lyrics.endswith("。"):
        lyrics += "。"
    prompt = (
        "subject_definitions:\n"
        "<Subject 1>: The deep-voiced titan whose voice timbre matches <Audio 1>.\n\n"
        "summary:\n<Subject 1> speaks each Chinese character as a separate short sentence.\n\n"
        "detailed_description:\nStatic portrait. (S1) pronounces each character separately, "
        "with a distinct pause after each one: <d>[Chinese] %s</d>\n\n"
        "overall_soundscape:\nSilent gaps between characters; clean close voice, no music, no background noise.\n"
    ) % lyrics
    pf = os.path.join(td, "dub_prompt.txt")
    with open(pf, "w", encoding="utf-8-sig") as f:
        f.write(prompt)
    out = os.path.join(td, "dub_voice.wav")
    cmd = [TELA, "render", "--preset", PRESET, "--quant", "dit=int8", "--quant", "text=int8",
           "--quant", "vae-video-dec=int8", "--dub", silent, "--ref", voice_path,
           "--audio", "generate", "--seed", "42", "--prompt", "@" + pf, "-o", out]
    if log:
        log("角色音色朗读生成中（tela --dub，约 1–2 分钟）…")
    p = subprocess.run(cmd, creationflags=CREATE_NO_WINDOW, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900)
    if p.returncode != 0:
        raise RuntimeError("角色音色朗读失败：%s" % ((p.stderr or p.stdout).strip()[-300:]))
    sr, samples = _wav_load(out)
    segs = None
    got = []
    for rel in (0.05, 0.08, 0.12, 0.03, 0.02):
        got = _segment_voiced(samples, sr, rel=rel, min_gap=0.15, min_len=0.10)
        if len(got) == n:
            segs = got
            break
    if segs is None:
        raise RuntimeError("角色音色朗读切出 %d 段（需要 %d 字），请重试" % (len(got), n))
    return sr, samples, segs


def build_pitch_guide(items, bpm=120.0, out_path=None, log=None, voice_path=None, voice_size="736x416"):
    """items: [{text, note, beats}] -> 生成逐字音高 guide.wav（44100Hz 16bit mono）。返回信息字典。"""
    if not items:
        raise ValueError("没有可合成的唱词")
    bpm = float(bpm)
    if bpm <= 0:
        raise ValueError("BPM 必须大于 0")
    out_path = out_path or os.path.join(GUIDE_DIR, "lyrics_guide.wav")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    infos = []
    chunks = []
    total_samples = 0
    global_f0 = 220.0
    with tempfile.TemporaryDirectory(prefix="h3sing_") as td:
        raw_dir = os.path.join(td, "raw")
        os.makedirs(raw_dir)
        synth_items = []
        for i, it in enumerate(items):
            it = dict(it)
            it["raw"] = os.path.join(raw_dir, "%03d.wav" % i)
            synth_items.append({"text": it["text"], "path": it["raw"]})
            infos.append(it)
        phrase_ok = False
        phrase_sr = 0
        phrase_samples = None
        phrase_times = None
        voice_sr = 0
        voice_samples = None
        voice_segs = None
        if voice_path:
            if log:
                log("角色音色模式：让角色逐字朗读台词（约 1–2 分钟）…")
            voice_sr, voice_samples, voice_segs = _h3_dub_voice(
                voice_path, [it["text"] for it in infos], voice_size, td, log=log)
            fs = []
            for (a, b) in voice_segs:
                seg = voice_samples[int(a * voice_sr):int(b * voice_sr)]
                seg = _trim_silence(seg, voice_sr)
                f = _estimate_f0(seg, voice_sr)
                if f > 0:
                    fs.append(f)
            if fs:
                fs.sort()
                global_f0 = fs[len(fs) // 2]
        else:
            try:
                if log:
                    log("系统 TTS 整句合成中（%d 字）…" % len(infos))
                pw, phrase_times = _sapi_synth_phrase([it["text"] for it in infos], td, log=log)
                phrase_sr, phrase_samples = _wav_load(pw)
                phrase_ok = True
            except Exception as e:
                if log:
                    log("整句合成未成功（%s），回退逐字合成" % str(e)[:120])
            if not phrase_ok:
                if log:
                    log("系统 TTS 逐字合成中（%d 个）…" % len(infos))
                _sapi_synth_many(synth_items, td, log=log)
        for i, it in enumerate(infos):
            if voice_path:
                a, b = voice_segs[i]
                seg = voice_samples[int(a * voice_sr):int(b * voice_sr)]
                seg = _trim_silence(seg, voice_sr)
                if len(seg) < int(voice_sr * 0.02):
                    raise RuntimeError("角色朗读第 %d 个字为空" % (i + 1))
                sr, samples = voice_sr, seg
            else:
                if phrase_ok:
                    a = int(round(phrase_times[i] * phrase_sr))
                    b = int(round(phrase_times[i + 1] * phrase_sr))
                    seg = phrase_samples[max(0, a):min(len(phrase_samples), b)]
                    seg = _trim_silence(seg, phrase_sr)
                    if len(seg) < int(phrase_sr * 0.02):
                        raise RuntimeError("整句切分后第 %d 个字为空" % (i + 1))
                    _write_wav(it["raw"], seg, phrase_sr)
                sr, samples = _wav_load(it["raw"])
            midi = note_to_midi(it["note"])
            target_hz = note_to_hz(midi)
            target_dur = float(it["beats"]) * 60.0 / bpm
            if target_dur <= 0:
                raise ValueError("拍数必须大于 0：%s" % it["text"])
            dur = len(samples) / float(sr) if sr else 0.0
            if dur <= 0.01:
                raise RuntimeError("第 %d 个字「%s」输出为空" % (i + 1, it["text"]))
            f0 = _estimate_f0(samples, sr)
            if f0 <= 0:
                f0 = global_f0 if voice_path else 220.0
            max_ratio = 8.0 if voice_path else 4.0
            ratio = max(0.5, min(target_hz / f0, max_ratio))
            tempo = dur / target_dur
            tempo = max(0.3, min(tempo, 5.0))
            shifted = os.path.join(td, "shift_%03d.wav" % i)
            src_wav = it["raw"]
            if voice_path:
                src_wav = os.path.join(td, "voice_seg_%03d.wav" % i)
                _write_wav(src_wav, samples, sr)
            _shift_wav(src_wav, shifted, ratio, tempo)
            with wave.open(shifted, "rb") as w:
                data = w.readframes(w.getnframes())
                sch = w.getnchannels()
            if sch > 1:
                raise RuntimeError("变调输出不是单声道")
            data = _fade_bytes(data, sr=44100, ms=4)
            target_n = int(round(target_dur * 44100))
            need = target_n * 2
            if len(data) < need:
                data = data + b"\x00" * (need - len(data))
            else:
                data = data[:need]
            chunks.append(data)
            total_samples += target_n
            it["target_hz"] = target_hz
            it["f0"] = f0
            it["ratio"] = ratio
            it["duration"] = target_dur
            if log and (i % 4 == 0 or i == len(infos) - 1):
                log("  音高 %s/%s：%s %.1fHz（原 %.1fHz ×%.2f，%.2fs）" %
                    (i + 1, len(infos), it["note"], target_hz, f0, ratio, target_dur))
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"".join(chunks))
    return {"path": out_path, "duration": total_samples / 44100.0, "segments": infos}


class App:
    def __init__(self, root):
        self.root = root
        self.render_proc = None
        self.serve_proc = None
        self._render_outfile = None
        self._sr_proc = None
        self._sr_cancel = False
        self._resize_job = None
        self._ui_w = 0
        self.uf = 1.0
        self._banner_src = None
        self._banner_photo = None
        self.ref_imgs = []
        self.voice_path = ""
        self.hidden_prompt = ""
        self.char_aliases = []
        self.char_bindings = []
        self.multi_char_pkgs = []
        self.multi_voice_paths = []
        self.sing_guide_path = ""
        self._pitch_win = None
        self._pitch_rows = []

        root.title("MiniMax-H3 工作室")
        try:
            ico = asset_path("app.ico")
            if os.path.exists(ico):
                root.iconbitmap(ico)
        except Exception:
            pass

        try:
            self.ds = max(1.0, root.winfo_fpixels("1i") / 96.0)
        except Exception:
            self.ds = 1.0

        self._make_fonts()
        self._setup_style()

        w = int(1240 * self.ds)
        h = int(880 * self.ds)
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w = min(w, sw - 60)
        h = min(h, sh - 80)
        x = max(0, (sw - w) // 2)
        root.geometry("%dx%d+%d+%d" % (w, h, x, 10))
        root.minsize(int(980 * self.ds), int(640 * self.ds))

        self._build_ui()
        self._refresh_status()
        self.root.bind("<Configure>", self._on_configure)
        self.root.after(80, self._apply_scale)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log("MiniMax-H3 Studio 就绪。8GB 显存下首次渲染约 2 分钟，属正常。")
        self.root.after(500, self._auto_clean_tela_cache)

    # ---------- 字体 / 样式 ----------
    def _make_fonts(self):
        base = {
            "title": 30,
            "sub": 14,
            "section": 13,
            "body": 13,
            "small": 12,
            "btn": 14,
            "btn_big": 15,
            "log": 12,
            "combo": 12,
        }
        self.fonts = {}
        for name, px in base.items():
            fam = UI_FONT_MONO if name == "log" else UI_FONT
            weight = "bold" if name in ("title", "btn", "btn_big", "section") else "normal"
            f = tkfont.Font(family=fam, size=-px, weight=weight)
            self.fonts[name] = (f, px)

    def _font(self, name):
        return self.fonts[name][0]

    def _setup_style(self):
        self.style = ttk.Style(self.root)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass
        self.style.configure(
            "Dark.TCombobox",
            fieldbackground=FIELD, background=CARD2, foreground=TEXT,
            arrowcolor=MUTED, bordercolor=BORDER, lightcolor=FIELD, darkcolor=FIELD,
            padding=3,
        )
        self.style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", FIELD), ("disabled", CARD)],
            foreground=[("readonly", TEXT), ("disabled", MUTED)],
            selectbackground=[("readonly", FIELD)],
            selectforeground=[("readonly", TEXT)],
        )
        for pat, val in (
            ("*TCombobox*Listbox.background", FIELD),
            ("*TCombobox*Listbox.foreground", TEXT),
            ("*TCombobox*Listbox.selectBackground", ACCENT),
            ("*TCombobox*Listbox.selectForeground", "#06101f"),
        ):
            try:
                self.root.option_add(pat, val)
            except Exception:
                pass
        try:
            self.style.configure("Studio.TNotebook", background=BG, borderwidth=0,
                                 tabmargins=(0, 0, 0, 0), relief="flat")
            self.style.configure("Studio.TNotebook.Tab", background=CARD, foreground=MUTED,
                                 padding=(18, 10), font=self._font("btn"), borderwidth=0)
            self.style.map("Studio.TNotebook.Tab",
                           background=[("selected", CARD2), ("active", "#44324b")],
                           foreground=[("selected", ACCENT), ("active", TEXT)],
                           expand=[("selected", (0, 0, 0, 1))])
        except Exception:
            pass

    # ---------- 界面 ----------
    def _build_ui(self):
        self._build_ui_v2()

    def _build_ui_v2(self):
        ds = self.ds
        self.root.configure(bg=BG)
        self.root.grid_rowconfigure(0, weight=0)
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_rowconfigure(2, weight=0)
        self.root.grid_columnconfigure(0, weight=1)

        # ---- 顶部横幅 ----
        self.banner = tk.Canvas(self.root, height=int(96 * ds), bg=CARD, highlightthickness=0)
        self.banner.grid(row=0, column=0, sticky="ew")

        # ---- 主区域：左侧标签页 + 右侧常驻日志 ----
        shell = tk.Frame(self.root, bg=BG)
        shell.grid(row=1, column=0, sticky="nsew", padx=int(16 * ds), pady=(int(10 * ds), int(8 * ds)))
        shell.grid_rowconfigure(0, weight=1)
        shell.grid_columnconfigure(0, weight=1)
        shell.grid_columnconfigure(1, weight=0, minsize=int(380 * ds))

        def card(parent, title, subtitle=""):
            outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
            head = tk.Frame(outer, bg=CARD)
            head.pack(fill="x", padx=int(16 * ds), pady=(int(11 * ds), int(4 * ds)))
            bar = tk.Frame(head, bg=ACCENT, width=int(4 * ds), height=int(18 * ds))
            bar.pack(side="left", padx=(0, int(8 * ds)))
            bar.pack_propagate(False)
            tk.Label(head, text=title, font=self._font("section"), bg=CARD, fg=TEXT, anchor="w").pack(side="left")
            if subtitle:
                tk.Label(head, text=subtitle, font=self._font("small"), bg=CARD, fg=MUTED, anchor="w").pack(
                    side="left", padx=(int(10 * ds), 0))
            inner = tk.Frame(outer, bg=CARD)
            inner.pack(fill="both", expand=True, padx=int(16 * ds), pady=(int(2 * ds), int(11 * ds)))
            return outer, inner

        def row(parent, pady=None):
            r = tk.Frame(parent, bg=CARD)
            r.pack(fill="x", pady=(0, int(6 * ds)) if pady is None else pady)
            return r

        def label(p, text):
            return tk.Label(p, text=text, font=self._font("small"), bg=CARD, fg=MUTED)

        def chk(p, text, var, padx=0):
            w = tk.Checkbutton(p, text=text, variable=var, font=self._font("small"), bg=CARD, fg=TEXT,
                               selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT,
                               highlightthickness=0, bd=0)
            if padx:
                w.pack(side="left", padx=(int(padx * ds), 0))
            return w

        def muted(p, text):
            return tk.Label(p, text=text, font=self._font("small"), bg=CARD, fg=MUTED, anchor="w", justify="left")

        def entry(p, var, width=None):
            kw = dict(textvariable=var, font=self._font("combo"), bg=FIELD, fg=TEXT, insertbackground=TEXT,
                      relief="flat", highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1)
            if width is not None:
                kw["width"] = width
            return tk.Entry(p, **kw)

        # ---- 左侧标签页 ----
        self.nb = ttk.Notebook(shell, style="Studio.TNotebook")
        self.nb.grid(row=0, column=0, sticky="nsew", padx=(0, int(12 * ds)))

        tab_create = tk.Frame(self.nb, bg=BG)
        tab_char = tk.Frame(self.nb, bg=BG)
        tab_long = tk.Frame(self.nb, bg=BG)
        tab_tools = tk.Frame(self.nb, bg=BG)
        self.nb.add(tab_create, text="  ① 创作  ")
        self.nb.add(tab_char, text="  ② 角色与素材  ")
        self.nb.add(tab_long, text="  ③ 长视频与画质  ")
        self.nb.add(tab_tools, text="  ④ 工具  ")

        # ---------- ① 创作 ----------
        pcard, pin = card(tab_create, "提示词", "描述画面、动作、镜头与台词；<d>…</d> 内为台词")
        pcard.pack(fill="both", expand=True, pady=(0, int(10 * ds)))
        self.prompt_box = tk.Text(pin, height=7, wrap="word", font=self._font("body"),
                                  bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                                  highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
                                  padx=int(10 * ds), pady=int(8 * ds), spacing1=2, spacing3=2)
        self.prompt_box.pack(fill="both", expand=True)
        self.prompt_box.insert("1.0", DEFAULT_PROMPT)

        gcard, gin = card(tab_create, "生成设置", "核心参数")
        gcard.pack(fill="x")
        r = row(gin)
        label(r, "输出类型").pack(side="left")
        self.mode_var = tk.StringVar(value=MODES[0])
        self.mode_cb = self._combo(r, self.mode_var, MODES, 12)
        self.mode_cb.pack(side="left", padx=(int(6 * ds), int(14 * ds)))
        self.mode_cb.bind("<<ComboboxSelected>>", self.on_mode_change)
        label(r, "尺寸").pack(side="left")
        self.size_var = tk.StringVar(value="736x416")
        self._combo(r, self.size_var, SIZES, 12).pack(side="left", padx=(int(6 * ds), int(14 * ds)))
        label(r, "时长").pack(side="left")
        self.frames_var = tk.StringVar(value="3.0 秒")
        self.frames_cb = self._combo(r, self.frames_var, DUR_LABELS, 8)
        self.frames_cb.pack(side="left", padx=(int(6 * ds), int(14 * ds)))
        label(r, "种子").pack(side="left")
        self.seed_var = tk.StringVar(value="42")
        entry(r, self.seed_var, 6).pack(side="left", padx=(int(6 * ds), 0))

        r = row(gin)
        label(r, "音频").pack(side="left")
        self.audio_var = tk.StringVar(value="generate")
        self.audio_cb = self._combo(r, self.audio_var, AUDIO, 14)
        self.audio_cb.pack(side="left", padx=(int(6 * ds), int(14 * ds)))
        self.no_speech_lock_var = tk.BooleanVar(value=True)
        chk(r, "无 <d> 台词时强制闭口（只有 <d>…</d> 才说话）", self.no_speech_lock_var).pack(side="left")

        r = row(gin, pady=(0, 0))
        label(r, "输出目录").pack(side="left")
        self.outdir_var = tk.StringVar(value=DEFAULT_OUT)
        entry(r, self.outdir_var).pack(side="left", fill="x", expand=True, padx=(int(6 * ds), int(6 * ds)))
        self._btn(r, "浏览…", self.browse_outdir).pack(side="left")
        self.open_after_var = tk.BooleanVar(value=True)
        chk(r, "完成后打开", self.open_after_var, padx=8).pack(side="left")

        # ---------- ② 角色与素材 ----------
        c1, cin = card(tab_char, "角色与知识库", "选中角色自动套用参考图 / 音色 / 首尾帧；隐性提示词不占主框")
        c1.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(cin)
        label(r, "角色预设").pack(side="left")
        self.char_var = tk.StringVar(value=CHAR_NONE)
        self.char_cb = self._combo(r, self.char_var, [CHAR_NONE] + self._char_list(), 20)
        self.char_cb.pack(side="left", padx=(int(6 * ds), int(8 * ds)))
        self.char_cb.bind("<<ComboboxSelected>>", self.on_char_change)
        self._btn(r, "刷新", self.refresh_characters).pack(side="left")
        self._btn(r, "多角色…", self.pick_multiple_characters).pack(side="left", padx=(int(6 * ds), 0))
        self._btn(r, "知识库…", self.open_knowledge_library).pack(side="left", padx=(int(6 * ds), 0))

        r = row(cin)
        self._btn(r, "隐性提示词…", self.edit_hidden_prompt).pack(side="left")
        self._btn(r, "清除隐性", self.clear_hidden_prompt).pack(side="left", padx=(int(6 * ds), 0))
        self.hidden_label = tk.Label(r, text="隐性提示词：无", anchor="w", font=self._font("small"),
                                     bg=CARD, fg=ACCENT)
        self.hidden_label.pack(side="left", padx=(int(10 * ds), 0))
        self.kb_label = tk.Label(cin, anchor="w", justify="left", font=self._font("small"), bg=CARD, fg=MUTED,
                                 wraplength=int(620 * ds),
                                 text="知识库：输入“后空翻”“大笑”“忧郁地独舞”“2D动漫”“水墨”等关键词会自动匹配动作/神态/舞蹈/运镜/方向/风格库，动作类会自动带上人体动力链与舞蹈连贯性通则；审美库自动加载通用审美，无需写专业术语（细节不占提示词框）")
        self.kb_label.pack(fill="x", pady=(int(6 * ds), 0))

        c2, cin2 = card(tab_char, "图片素材", "首帧（图生视频）/ 尾帧（可选）/ 参考图（可多选）")
        c2.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(cin2)
        label(r, "首帧图").pack(side="left", padx=(0, int(8 * ds)))
        self.first_frame_var = tk.StringVar(value="")
        self.first_entry = entry(r, self.first_frame_var)
        self.first_entry.pack(side="left", fill="x", expand=True, padx=(0, int(6 * ds)))
        self.btn_first = self._btn(r, "选择图片…", self.browse_first_frame)
        self.btn_first.pack(side="left")
        self.btn_first_clear = self._btn(r, "清除", self.clear_first_frame)
        self.btn_first_clear.pack(side="left", padx=(int(6 * ds), 0))

        r = row(cin2)
        label(r, "尾帧图").pack(side="left", padx=(0, int(8 * ds)))
        self.last_frame_var = tk.StringVar(value="")
        self.last_entry = entry(r, self.last_frame_var)
        self.last_entry.pack(side="left", fill="x", expand=True, padx=(0, int(6 * ds)))
        self.btn_last = self._btn(r, "选择图片…", self.browse_last_frame)
        self.btn_last.pack(side="left")
        self.btn_last_clear = self._btn(r, "清除", self.clear_last_frame)
        self.btn_last_clear.pack(side="left", padx=(int(6 * ds), 0))

        r = row(cin2, pady=(0, 0))
        label(r, "参考图").pack(side="left", padx=(0, int(14 * ds)))
        self.refs_var = tk.StringVar(value="")
        self.refs_entry = tk.Entry(r, textvariable=self.refs_var, font=self._font("combo"),
                                   bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                                   highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
                                   state="readonly", readonlybackground=FIELD)
        self.refs_entry.pack(side="left", fill="x", expand=True, padx=(0, int(6 * ds)))
        self.btn_refs_pick = self._btn(r, "选择图片…", self.browse_refs)
        self.btn_refs_pick.pack(side="left")
        self.btn_refs_clear = self._btn(r, "清除", self.clear_refs)
        self.btn_refs_clear.pack(side="left", padx=(int(6 * ds), 0))

        c3, cin3 = card(tab_char, "声音与唱词", "角色音色参考 · 插入台词 · 唱词音高")
        c3.pack(fill="x")
        r = row(cin3, pady=(0, 0))
        label(r, "角色音色").pack(side="left", padx=(0, int(8 * ds)))
        self.voice_var = tk.StringVar(value="")
        self.voice_entry = entry(r, self.voice_var)
        self.voice_entry.pack(side="left", fill="x", expand=True, padx=(0, int(6 * ds)))
        self.btn_voice_pick = self._btn(r, "选择音频…", self.browse_voice)
        self.btn_voice_pick.pack(side="left")
        self.btn_voice_clear = self._btn(r, "清除", self.clear_voice)
        self.btn_voice_clear.pack(side="left", padx=(int(6 * ds), 0))
        self.btn_voice_line = self._btn(r, "插入台词…", self.insert_voice_line)
        self.btn_voice_line.pack(side="left", padx=(int(6 * ds), 0))
        self.btn_pitch = self._btn(r, "唱词音高…", self.open_pitch_editor)
        self.btn_pitch.pack(side="left", padx=(int(6 * ds), 0))

        # ---------- ③ 长视频与画质 ----------
        l1, lin = card(tab_long, "长视频与连贯性", "自动分段、续写与合并")
        l1.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(lin)
        self.long_video_var = tk.BooleanVar(value=False)
        chk(r, "长视频分段（自动合并）", self.long_video_var).pack(side="left")
        label(r, "每段").pack(side="left", padx=(int(12 * ds), 0))
        self.seg_len_var = tk.StringVar(value="5.2 秒")
        self._combo(r, self.seg_len_var, LONG_SEG_LABELS, 8).pack(side="left", padx=(int(6 * ds), int(16 * ds)))
        label(r, "首帧冻结").pack(side="left")
        self.hold_frames_var = tk.StringVar(value="8 帧")
        self._combo(r, self.hold_frames_var, ["关", "4 帧", "8 帧", "12 帧", "17 帧", "22 帧"], 6).pack(
            side="left", padx=(int(6 * ds), 0))

        r = row(lin)
        self.smart_long_var = tk.BooleanVar(value=True)
        chk(r, "智能续写", self.smart_long_var).pack(side="left")
        self.native_extend_var = tk.BooleanVar(value=True)
        chk(r, "原生续写（尾帧锁帧）", self.native_extend_var, padx=10).pack(side="left")
        self.subject_lock_var = tk.BooleanVar(value=True)
        chk(r, "主体点名册", self.subject_lock_var, padx=10).pack(side="left")
        self.scene_auto_var = tk.BooleanVar(value=True)
        chk(r, "场景方向推理", self.scene_auto_var, padx=10).pack(side="left")

        muted(lin, "提示词可用 || 分段；[新镜头] 可开启独立机位。原生续写仅在音频为 none 时启用，否则自动回退为尾帧接龙。").pack(
            fill="x", pady=(int(4 * ds), 0))

        l2, lin2 = card(tab_long, "显存与画质", "根据本机显存选择策略")
        l2.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(lin2)
        label(r, "显存策略").pack(side="left")
        self.vram_var = tk.StringVar(value=VRAM_PROFILES[0][0])
        self._combo(r, self.vram_var, [p[0] for p in VRAM_PROFILES], 16).pack(
            side="left", padx=(int(6 * ds), int(12 * ds)))
        label(r, "低档位自动分窗、减少预载；长视频长于 33.5 秒也会自动分窗拼接").pack(side="left")

        r = row(lin2, pady=(int(8 * ds), 0))
        self.upscale_2x_var = tk.BooleanVar(value=False)
        chk(r, "2x 超分（完成后自动）", self.upscale_2x_var).pack(side="left")
        label(r, "Real-ESRGAN 2x：图片→*_2x.png，视频→*_2x.mp4，保留原文件").pack(side="left", padx=(int(12 * ds), 0))

        l3, lin3 = card(tab_long, "LoRA（可选）", "加载 .safetensors 微调权重，不选则使用预设自带 LoRA")
        l3.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(lin3)
        label(r, "LoRA 文件").pack(side="left")
        self.lora_path_var = tk.StringVar(value="")
        entry(r, self.lora_path_var).pack(side="left", fill="x", expand=True, padx=(int(6 * ds), int(6 * ds)))
        self._btn(r, "选择…", self.browse_lora).pack(side="left")
        self._btn(r, "清除", self.clear_lora).pack(side="left", padx=(int(6 * ds), 0))
        self._btn(r, "打开 LoRA 目录", self.open_lora_dir).pack(side="left", padx=(int(6 * ds), 0))

        r = row(lin3, pady=(int(6 * ds), 0))
        label(r, "强度").pack(side="left")
        self.lora_strength_var = tk.StringVar(value="1.0")
        entry(r, self.lora_strength_var, width=6).pack(side="left", padx=(int(6 * ds), int(14 * ds)))
        label(r, "模式").pack(side="left")
        self.lora_mode_var = tk.StringVar(value="fold")
        self._combo(r, self.lora_mode_var, ["fold", "branch", "ref"], 8).pack(side="left", padx=(int(6 * ds), int(12 * ds)))
        muted(r, "常用强度 0.5~1.0；fold 加载更快，若权重不兼容可换 branch/ref").pack(side="left")

        # ---------- ④ 工具 ----------
        t1, tin = card(tab_tools, "输出与媒体工具", "生成之外的常用操作")
        t1.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(tin, pady=(0, 0))
        self._btn(r, "打开输出目录", self.open_outdir).pack(side="left")
        self._btn(r, "素材库…", self.open_library).pack(side="left", padx=(int(8 * ds), 0))
        self._btn(r, "混音…", self.open_mix_dialog).pack(side="left", padx=(int(8 * ds), 0))

        t2, tin2 = card(tab_tools, "运行环境与本地服务", "诊断本机 tela / 模型 / 服务状态")
        t2.pack(fill="x", pady=(0, int(8 * ds)))
        r = row(tin2, pady=(0, 0))
        self._btn(r, "检查环境", self.check_env).pack(side="left")
        self.btn_srv = self._btn(r, "启动本地服务", self.start_server)
        self.btn_srv.pack(side="left", padx=(int(8 * ds), 0))
        self.btn_srv_stop = self._btn(r, "停止服务", self.stop_server)
        self.btn_srv_stop.configure(state="disabled")
        self.btn_srv_stop.pack(side="left", padx=(int(8 * ds), 0))
        muted(tin2, "本地服务用于调试接口；日常生成直接点击下方「生成视频」即可。").pack(fill="x", pady=(int(8 * ds), 0))

        t3, tin3 = card(tab_tools, "界面提示", "")
        t3.pack(fill="x")
        muted(tin3, "① 创作：提示词、输出参数、输出目录\n② 角色与素材：角色预设、知识库、首尾帧/参考图、角色音色与唱词\n③ 长视频与画质：分段续写、主体/场景控制、显存、2x 超分\n④ 工具：输出目录、素材库、混音、环境检查与本地服务").pack(fill="x")

        t4, tin4 = card(tab_tools, "灵感画廊", "本地 MiniMax-H3 生成 · 点击缩略图可换主视觉")
        t4.pack(fill="x")
        gal = tk.Frame(tin4, bg=CARD)
        gal.pack(fill="x")
        self._gallery_photos = []
        for fn, title in (("art_garden.png", "春日园林"), ("art_meadow.png", "暖阳花海"), ("art_city.png", "霓虹老街")):
            pth = asset_path(os.path.join("art", fn))
            cell = tk.Frame(gal, bg=CARD2, highlightbackground=BORDER, highlightthickness=1)
            cell.pack(side="left", fill="x", expand=True, padx=(0, int(8 * ds)))
            try:
                if not os.path.exists(pth):
                    raise FileNotFoundError(pth)
                im = Image.open(pth).convert("RGB")
                im.thumbnail((int(196 * ds), int(111 * ds)), Image.LANCZOS)
                ph = ImageTk.PhotoImage(im)
                self._gallery_photos.append(ph)
                lbl = tk.Label(cell, image=ph, bg=CARD2, cursor="hand2")
                lbl.pack(padx=int(4 * ds), pady=(int(4 * ds), int(2 * ds)))
                cap = tk.Label(cell, text=title, font=self._font("small"), bg=CARD2, fg=TEXT, cursor="hand2")
                cap.pack(pady=(0, int(4 * ds)))

                def make_cb(pp=pth):
                    def _cb(_e=None):
                        if not HAS_PIL or not os.path.exists(pp):
                            return
                        self._banner_asset = pp
                        self._banner_src = Image.open(pp).convert("RGB")
                        self._draw_banner()
                        self.log("主视觉已切换：" + os.path.basename(pp))
                    return _cb
                cb = make_cb()
                lbl.bind("<Button-1>", cb)
                cap.bind("<Button-1>", cb)
            except Exception:
                tk.Label(cell, text=title, font=self._font("small"), bg=CARD2, fg=MUTED).pack(pady=int(18 * ds))

        # ---- 右侧常驻日志（大窗/最大化也始终可见） ----
        lcard = tk.Frame(shell, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        lcard.grid(row=0, column=1, sticky="nsew")
        lcard.grid_rowconfigure(1, weight=1)
        lcard.grid_columnconfigure(0, weight=1)
        lhead = tk.Frame(lcard, bg=CARD)
        lhead.grid(row=0, column=0, columnspan=2, sticky="ew", padx=int(14 * ds), pady=(int(11 * ds), int(6 * ds)))
        lbar = tk.Frame(lhead, bg=ACCENT, width=int(4 * ds), height=int(18 * ds))
        lbar.pack(side="left", padx=(0, int(8 * ds)))
        lbar.pack_propagate(False)
        tk.Label(lhead, text="运行日志", font=self._font("section"), bg=CARD, fg=TEXT).pack(side="left")
        tk.Label(lhead, text="LOG", font=self._font("small"), bg=CARD, fg=MUTED).pack(side="left", padx=(int(6 * ds), 0))

        def log_copy():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(self.log_box.get("1.0", "end-1c"))
            except Exception:
                pass

        def log_clear():
            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.configure(state="disabled")

        for txt, cmd in (("复制", log_copy), ("清空", log_clear)):
            tk.Button(lhead, text=txt, command=cmd, font=self._font("small"), bg=CARD2, fg=MUTED,
                      activebackground="#46364f", activeforeground=TEXT, relief="flat", bd=0,
                      highlightthickness=0, cursor="hand2", padx=int(9 * ds), pady=int(4 * ds)).pack(
                side="right", padx=(int(4 * ds), 0))

        logwrap = tk.Frame(lcard, bg="#140f18")
        logwrap.grid(row=1, column=0, sticky="nsew", padx=int(12 * ds), pady=(0, int(8 * ds)))
        logwrap.grid_rowconfigure(0, weight=1)
        logwrap.grid_columnconfigure(0, weight=1)
        self.log_box = tk.Text(logwrap, height=8, state="disabled", wrap="word", font=self._font("log"),
                               bg="#140f18", fg="#efdfcf", insertbackground=TEXT, relief="flat",
                               highlightthickness=0, padx=int(10 * ds), pady=int(8 * ds))
        sb = tk.Scrollbar(logwrap, command=self.log_box.yview, troughcolor="#140f18",
                          bg=CARD2, activebackground=ACCENT, width=12)
        self.log_box.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns")
        self.log_box.grid(row=0, column=0, sticky="nsew")
        tk.Label(lcard, text="实时显示生成进度、参数与诊断信息", font=self._font("small"), bg=CARD, fg=MUTED,
                 anchor="w").grid(row=2, column=0, columnspan=2, sticky="ew", padx=int(14 * ds), pady=(0, int(8 * ds)))

        # ---- 底部操作栏 ----
        abar = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        abar.grid(row=2, column=0, sticky="ew", padx=int(16 * ds), pady=(0, int(12 * ds)))
        self.btn_gen = self._btn(abar, "▶ 生成视频", self.start_render, kind="primary")
        self.btn_gen.pack(side="left", padx=(int(12 * ds), 0), pady=int(10 * ds))
        self.btn_stop = self._btn(abar, "■ 停止", self.stop_render, kind="danger")
        self.btn_stop.configure(state="disabled")
        self.btn_stop.pack(side="left", padx=(int(8 * ds), 0), pady=int(10 * ds))
        self.status_var = tk.StringVar(value="状态：…")
        tk.Label(abar, textvariable=self.status_var, font=self._font("small"), bg=CARD, fg=OK,
                 anchor="w").pack(side="left", padx=(int(14 * ds), 0))
        tk.Label(abar, text="MiniMax-H3 · 本地离线", font=self._font("small"), bg=CARD, fg=MUTED).pack(
            side="right", padx=int(14 * ds))

    def _combo(self, parent, var, values, width):
        return ttk.Combobox(parent, textvariable=var, values=values, width=width,
                            state="readonly", style="Dark.TCombobox",
                            font=self._font("combo"))

    def _btn(self, parent, text, command, kind="normal"):
        ds = self.ds
        if kind == "primary":
            bg_, fg_, abg = ACCENT, "#1c111a", ACCENT_HOVER
        elif kind == "danger":
            bg_, fg_, abg = "#3a1d24", DANGER, "#4a2530"
        else:
            bg_, fg_, abg = CARD2, TEXT, "#46364f"
        return tk.Button(parent, text=text, command=command, font=self._font("btn"),
                         bg=bg_, fg=fg_, activebackground=abg, activeforeground=fg_,
                         relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                         padx=int(14 * ds), pady=int(7 * ds))

    # ---------- 缩放 ----------
    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        if self._resize_job is not None:
            try:
                self.root.after_cancel(self._resize_job)
            except Exception:
                pass
        self._resize_job = self.root.after(150, self._apply_scale)

    def _apply_scale(self):
        self._resize_job = None
        w = self.root.winfo_width()
        if w < 10:
            return
        uf = max(0.94, min(1.16, w / (1240.0 * self.ds)))
        key = round(uf * 100)
        if key != self._ui_w:
            self._ui_w = key
            self.uf = uf
            for name, (f, px) in self.fonts.items():
                f.configure(size=-max(9, int(round(px * self.ds * uf))))
            try:
                self.root.option_add("*TCombobox*Listbox.font", str(self._font("combo")))
            except Exception:
                pass
        if hasattr(self, 'kb_label'):
            try:
                self.kb_label.configure(wraplength=max(int(360 * self.ds), w - int(470 * self.ds)))
            except Exception:
                pass
        self._draw_banner()

    # ---------- 顶部横幅 ----------
    def _draw_banner(self):
        c = self.banner
        if c is None:
            return
        c.delete("all")
        w = c.winfo_width()
        try:
            h = int(c.cget("height"))
        except Exception:
            h = 168
        if w < 10:
            return
        if HAS_PIL:
            try:
                if self._banner_src is None:
                    p = getattr(self, "_banner_asset", None) or asset_path("art/art_banner.png")
                    if not os.path.exists(p):
                        p = asset_path("banner_raw.png")
                    if os.path.exists(p):
                        self._banner_asset = p
                        self._banner_src = Image.open(p).convert("RGB")
                if self._banner_src is not None:
                    self._paint_banner(self._banner_src, c, w, h)
                    return
            except Exception:
                pass
        c.create_text(int(28 * self.ds), h // 2, text="MiniMax-H3", fill=TEXT,
                      anchor="w", font=self._font("title"))
        c.create_text(int(28 * self.ds), h // 2 + int(34 * self.ds),
                      text="本地视频 · 图片生成工作室", fill=MUTED, anchor="w",
                      font=self._font("sub"))

    def _paint_banner(self, src, c, w, h):
        iw, ih = src.size
        sc = max(w / iw, h / ih)
        nw, nh = int(iw * sc) + 1, int(ih * sc) + 1
        im = src.resize((nw, nh), Image.LANCZOS)
        left = (nw - w) // 2
        top = (nh - h) // 2
        im = im.crop((left, top, left + w, top + h)).convert("RGBA")

        grad = Image.new("L", (w, 1))
        px = grad.load()
        lim = max(1, int(w * 0.62))
        for x in range(w):
            t = min(1.0, x / lim)
            px[x, 0] = int(236 * (1 - t) ** 1.6)
        grad = grad.resize((w, h))
        overlay = Image.new("RGBA", (w, h), (20, 12, 24, 0))
        overlay.putalpha(grad)
        im.alpha_composite(overlay)

        uf = self.uf
        title_px = max(24, int(34 * uf))
        sub_px = max(13, int(15 * uf))
        try:
            f_title = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", title_px)
            f_sub = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", sub_px)
        except Exception:
            f_title = ImageFont.load_default()
            f_sub = f_title
        d = ImageDraw.Draw(im)
        tx = int(30 * self.ds)
        d.text((tx, h // 2 - title_px // 2 - int(14 * uf)), "MiniMax-H3",
               font=f_title, fill=(252, 243, 231, 255))
        d.text((tx + 2, h // 2 + title_px // 2 - int(10 * uf)), "本地视频 · 图片生成工作室",
               font=f_sub, fill=(240, 211, 182, 255))

        self._banner_photo = ImageTk.PhotoImage(im)
        c.create_image(0, 0, anchor="nw", image=self._banner_photo)

    # ---------- 逻辑 ----------
    def log(self, msg):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", str(msg) + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _ui_log(self, msg):
        self.root.after(0, self.log, msg)

    def _auto_clean_tela_cache(self):
        """后台清理 tela 缓存，不阻塞界面。"""
        def _work():
            try:
                cleanup_tela_cache(log=lambda m: self.root.after(0, self.log, m))
            except Exception:
                pass
        threading.Thread(target=_work, daemon=True).start()

    def _missing_models(self):
        missing = []
        for name, rel, size in MODEL_NEEDS:
            p = os.path.join(MODELS, rel)
            if not os.path.exists(p) or os.path.getsize(p) != size:
                missing.append(name)
        return missing

    def _refresh_status(self):
        if not os.path.exists(TELA):
            self.status_var.set("状态：未找到 tela.exe")
            return
        miss = self._missing_models()
        if miss:
            self.status_var.set("状态：模型缺失 " + ",".join(miss))
        else:
            self.status_var.set("状态：就绪（INT8 模型已就位）")

    def on_mode_change(self, event=None):
        is_image = self.mode_var.get().startswith("图片")
        self.frames_cb.configure(state="disabled" if is_image else "readonly")
        self.audio_cb.configure(state="disabled" if is_image else "readonly")
        for w in (self.first_entry, self.last_entry, self.voice_entry):
            w.configure(state="disabled" if is_image else "normal")
        for b in (self.btn_first, self.btn_first_clear, self.btn_last, self.btn_last_clear,
                  self.btn_refs_pick, self.btn_refs_clear,
                  self.btn_voice_pick, self.btn_voice_clear, self.btn_voice_line, self.btn_pitch):
            b.configure(state="disabled" if is_image else "normal")
        if is_image:
            self.frames_var.set("1 帧")
            self.audio_var.set("none")
            self.btn_gen.configure(text="▶ 生成图片")
        else:
            if self.frames_var.get() in ("1", "1 帧"):
                self.frames_var.set("3.0 秒")
            if self.audio_var.get() == "none":
                self.audio_var.set("generate")
            self.btn_gen.configure(text="▶ 生成视频")

    def browse_first_frame(self):
        p = filedialog.askopenfilename(
            title="选择首帧图片", filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp"), ("所有文件", "*.*")])
        if p:
            self.first_frame_var.set(p)
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()

    def clear_first_frame(self):
        self.first_frame_var.set("")

    def browse_last_frame(self):
        p = filedialog.askopenfilename(
            title="选择尾帧图片", filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp"), ("所有文件", "*.*")])
        if p:
            self.last_frame_var.set(p)
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()

    def clear_last_frame(self):
        self.last_frame_var.set("")

    def browse_refs(self):
        files = filedialog.askopenfilenames(
            title="选择参考图（可多选）",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"), ("所有文件", "*.*")])
        if files:
            self.set_refs(list(files))

    def set_refs(self, paths):
        self.ref_imgs = [p for p in paths if os.path.exists(p)]
        names = [os.path.basename(p) for p in self.ref_imgs]
        text = ("%d 张: " % len(names) + ", ".join(names)) if names else ""
        if len(text) > 80:
            text = text[:77] + "…"
        self.refs_var.set(text)
        if self.ref_imgs and self.mode_var.get().startswith("图片"):
            self.mode_var.set(MODES[0])
            self.on_mode_change()

    def clear_refs(self):
        self.ref_imgs = []
        self.refs_var.set("")

    def browse_lora(self):
        lora_dir = os.path.join(MODELS, "loras")
        p = filedialog.askopenfilename(
            title="选择 LoRA 文件（.safetensors）",
            initialdir=lora_dir if os.path.isdir(lora_dir) else MODELS,
            filetypes=[("LoRA / safetensors", "*.safetensors"), ("所有文件", "*.*")])
        if p:
            self.lora_path_var.set(p)

    def clear_lora(self):
        self.lora_path_var.set("")

    def open_lora_dir(self):
        lora_dir = os.path.join(MODELS, "loras")
        try:
            os.makedirs(lora_dir, exist_ok=True)
            os.startfile(lora_dir)
        except Exception as e:
            self.log("打开 LoRA 目录失败：%s" % e)

    def browse_voice(self):
        p = filedialog.askopenfilename(
            title="选择角色音色参考音频",
            filetypes=[("音频", "*.wav *.mp3 *.m4a *.ogg *.flac *.aac"), ("所有文件", "*.*")])
        if p:
            self.set_voice(p)

    def set_voice(self, path):
        if path and not os.path.exists(path):
            return
        self.voice_path = path or ""
        self.voice_var.set(self.voice_path)

    def clear_voice(self):
        self.voice_path = ""
        self.voice_var.set("")

    def _active_voices(self):
        paths = [p for p in getattr(self, "multi_voice_paths", []) if p]
        if paths:
            return paths
        v = (self.voice_path or self.voice_var.get() or "").strip()
        return [v] if v else []

    def insert_voice_line(self):
        line = simpledialog.askstring("插入台词", "角色要说的一句台词（中文/英文皆可）：", parent=self.root)
        if not line:
            return
        text = "\n<Subject 1> (S1), speaking with the voice timbre of <Audio 1>, says: <d>[Chinese] %s</d>" % line.strip()
        if self.mode_var.get().startswith("图片"):
            self.mode_var.set(MODES[0])
            self.on_mode_change()
        self.prompt_box.insert("end", text)
        self.prompt_box.see("end")

    # ---------- 唱词音高（逐字音调 -> guide 音轨） ----------
    def open_pitch_editor(self):
        if self._pitch_win is not None and self._pitch_win.winfo_exists():
            self._pitch_win.lift()
            self._pitch_win.focus_force()
            return
        ds = self.ds
        win = tk.Toplevel(self.root)
        self._pitch_win = win
        win.title("唱词音高 · 台词逐字音调")
        win.configure(bg=BG)
        w = int(780 * ds)
        h = int(720 * ds)
        win.geometry("%dx%d" % (w, h))
        win.minsize(int(620 * ds), int(480 * ds))
        win.transient(self.root)

        top = tk.Frame(win, bg=BG)
        top.pack(fill="x", padx=int(14 * ds), pady=(int(12 * ds), int(2 * ds)))
        tk.Label(top, text="唱词音高（逐字音调 → 本地合成 guide 音轨 → 自动套用）",
                 font=self._font("section"), bg=BG, fg=TEXT).pack(side="left")
        hint = ("从提示词里的 <d>…</d> 台词读取；每个字/词填音名（C4、D#4、F5，或简谱 1-7，' 升八度）"
                "和拍数。生成后音频下拉会自动切到「唱词」，点生成视频即强制使用这条音轨。"
                "用 UtaiSynthesizer 做好的角色歌声 WAV（已带音高与吐字）可直接点「导入歌声 WAV…」当作唱词音轨。")
        tk.Label(win, text=hint, font=self._font("small"), bg=BG, fg=MUTED,
                 justify="left", wraplength=int(740 * ds)).pack(fill="x", padx=int(14 * ds))

        lrow = tk.Frame(win, bg=BG)
        lrow.pack(fill="x", padx=int(14 * ds), pady=(int(8 * ds), int(2 * ds)))
        tk.Label(lrow, text="台词", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        self._pitch_lyrics = tk.Text(lrow, height=2, wrap="word", font=self._font("body"),
                                     bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                                     highlightbackground=BORDER, highlightcolor=ACCENT,
                                     highlightthickness=1, padx=int(8 * ds), pady=int(5 * ds))
        self._pitch_lyrics.pack(side="left", fill="x", expand=True, padx=(int(6 * ds), int(6 * ds)))
        self._pitch_lyrics.insert("1.0", extract_lyrics(self.prompt_box.get("1.0", "end")))
        self._btn(lrow, "从提示词重载", self._pitch_load_lyrics).pack(side="left")

        srow = tk.Frame(win, bg=BG)
        srow.pack(fill="x", padx=int(14 * ds), pady=(int(4 * ds), int(6 * ds)))
        tk.Label(srow, text="BPM", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        self._pitch_bpm_var = tk.StringVar(value="120")
        tk.Entry(srow, textvariable=self._pitch_bpm_var, width=6, font=self._font("combo"),
                 bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                 highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
                 justify="center").pack(side="left", padx=(int(5 * ds), int(14 * ds)))
        tk.Label(srow, text="默认每字拍数", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        self._pitch_beats_var = tk.StringVar(value="1")
        tk.Entry(srow, textvariable=self._pitch_beats_var, width=5, font=self._font("combo"),
                 bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                 highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
                 justify="center").pack(side="left", padx=(int(5 * ds), int(14 * ds)))
        self._btn(srow, "按台词生成字表", self._pitch_refresh_rows).pack(side="left")
        tk.Label(srow, text="例：C4 / D#4 / 5（简谱5）", font=self._font("small"),
                 bg=BG, fg=MUTED).pack(side="left", padx=(int(12 * ds), 0))

        vrow = tk.Frame(win, bg=BG)
        vrow.pack(fill="x", padx=int(14 * ds), pady=(0, int(6 * ds)))
        self._pitch_voice_var = tk.BooleanVar(value=bool(self.voice_path))
        tk.Checkbutton(vrow, text="用角色音色唱（先让角色逐字朗读，约多 1–2 分钟）",
                       variable=self._pitch_voice_var, font=self._font("small"),
                       bg=BG, fg=TEXT, selectcolor=FIELD, activebackground=BG,
                       activeforeground=TEXT, highlightthickness=0).pack(side="left")
        self._pitch_voice_lbl = tk.Label(
            vrow, text=(os.path.basename(self.voice_path) if self.voice_path
                        else "未选择角色音色（可在主界面「角色音色」里选）"),
            font=self._font("small"), bg=BG, fg=MUTED)
        self._pitch_voice_lbl.pack(side="left", padx=(int(10 * ds), 0))

        wrap = tk.Frame(win, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=int(14 * ds), pady=(0, int(6 * ds)))
        self._pitch_canvas = tk.Canvas(wrap, bg=CARD, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(wrap, command=self._pitch_canvas.yview, troughcolor=CARD,
                          bg=CARD2, activebackground=ACCENT, width=12)
        self._pitch_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._pitch_canvas.pack(side="left", fill="both", expand=True)
        self._pitch_frame = tk.Frame(self._pitch_canvas, bg=CARD)
        self._pitch_win_id = self._pitch_canvas.create_window((0, 0), window=self._pitch_frame, anchor="nw")
        self._pitch_frame.bind("<Configure>", lambda e: self._pitch_canvas.configure(
            scrollregion=self._pitch_canvas.bbox("all")))
        self._pitch_canvas.bind("<Configure>", lambda e: self._pitch_canvas.itemconfigure(
            self._pitch_win_id, width=e.width))
        win.bind("<MouseWheel>", lambda e: self._pitch_canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._pitch_status = tk.StringVar(value="尚未生成音轨")
        tk.Label(win, textvariable=self._pitch_status, font=self._font("small"), bg=BG, fg=MUTED,
                 anchor="w").pack(fill="x", padx=int(14 * ds))

        brow = tk.Frame(win, bg=BG)
        brow.pack(fill="x", padx=int(14 * ds), pady=(int(4 * ds), int(12 * ds)))
        self._pitch_btn_gen = self._btn(brow, "生成音轨并套用", self._pitch_generate, kind="primary")
        self._pitch_btn_gen.pack(side="left")
        self._btn(brow, "导入歌声 WAV…", self.import_sing_wav).pack(side="left", padx=(int(8 * ds), 0))
        self._btn(brow, "润色 WAV…", self.polish_sing_wav).pack(side="left", padx=(int(8 * ds), 0))
        self._btn(brow, "关闭", win.destroy).pack(side="left", padx=(int(8 * ds), 0))
        tk.Label(brow, text="生成后：音频=唱词，时长按音轨自动选帧", font=self._font("small"),
                 bg=BG, fg=MUTED).pack(side="right")

        self._pitch_rows = []
        self._pitch_refresh_rows()

    def _pitch_load_lyrics(self):
        txt = extract_lyrics(self.prompt_box.get("1.0", "end"))
        self._pitch_lyrics.delete("1.0", "end")
        self._pitch_lyrics.insert("1.0", txt)
        self._pitch_refresh_rows()
        if self._pitch_status is not None:
            self._pitch_status.set("已从提示词载入台词（%d 字）" % len(tokenize_lyrics(txt)))

    def _pitch_refresh_rows(self):
        if self._pitch_win is None or not self._pitch_win.winfo_exists():
            return
        frame = self._pitch_frame
        for ch in frame.winfo_children():
            ch.destroy()
        txt = self._pitch_lyrics.get("1.0", "end")
        tokens = tokenize_lyrics(txt)
        old = self._pitch_rows or []
        try:
            default_beats = (self._pitch_beats_var.get() or "1").strip() or "1"
        except Exception:
            default_beats = "1"
        ds = self.ds
        rows = []
        for i, tok in enumerate(tokens):
            note = "C4"
            beats = default_beats
            if i < len(old) and old[i].get("text") == tok:
                try:
                    note = old[i]["note_entry"].get() or "C4"
                    beats = old[i]["beats_entry"].get() or default_beats
                except Exception:
                    pass
            rowf = tk.Frame(frame, bg=CARD)
            rowf.pack(fill="x", padx=int(10 * ds), pady=int(2 * ds))
            tk.Label(rowf, text="%02d" % (i + 1), width=3, anchor="e",
                     font=self._font("log"), bg=CARD, fg=MUTED).pack(side="left")
            tk.Label(rowf, text=tok if len(tok) <= 4 else tok[:4], width=8, anchor="w",
                     font=self._font("body"), bg=CARD, fg=TEXT).pack(side="left", padx=(int(8 * ds), int(8 * ds)))
            tk.Label(rowf, text="音名", font=self._font("small"), bg=CARD, fg=MUTED).pack(side="left")
            note_entry = tk.Entry(rowf, width=7, font=self._font("combo"),
                                  bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                                  highlightbackground=BORDER, highlightcolor=ACCENT,
                                  highlightthickness=1, justify="center")
            note_entry.insert(0, note)
            note_entry.pack(side="left", padx=(int(5 * ds), int(12 * ds)))
            tk.Label(rowf, text="拍数", font=self._font("small"), bg=CARD, fg=MUTED).pack(side="left")
            beats_entry = tk.Entry(rowf, width=5, font=self._font("combo"),
                                   bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat",
                                   highlightbackground=BORDER, highlightcolor=ACCENT,
                                   highlightthickness=1, justify="center")
            beats_entry.insert(0, beats)
            beats_entry.pack(side="left", padx=(int(5 * ds), 0))
            rows.append({"text": tok, "note_entry": note_entry, "beats_entry": beats_entry})
        self._pitch_rows = rows
        if not tokens:
            tk.Label(frame, text="（没有台词：在上方写歌词，或点「从提示词重载」）",
                     font=self._font("small"), bg=CARD, fg=MUTED).pack(padx=int(12 * ds), pady=int(12 * ds))
        if getattr(self, "_pitch_status", None) is not None:
            self._pitch_status.set("字表：%d 个字" % len(tokens))

    def _pitch_generate(self):
        tokens = tokenize_lyrics(self._pitch_lyrics.get("1.0", "end"))
        if not tokens:
            messagebox.showwarning("唱词为空", "先在台词框写台词，或点「从提示词重载」", parent=self._pitch_win)
            return
        if [r["text"] for r in self._pitch_rows] != tokens:
            self._pitch_refresh_rows()
        items = []
        for i, r in enumerate(self._pitch_rows):
            note = r["note_entry"].get().strip()
            beats_txt = r["beats_entry"].get().strip()
            try:
                note_to_midi(note)
            except Exception as e:
                messagebox.showerror("音名错误", "第 %d 个字「%s」：%s" % (i + 1, r["text"], e),
                                     parent=self._pitch_win)
                return
            try:
                beats = float(beats_txt)
                if beats <= 0:
                    raise ValueError
            except Exception:
                messagebox.showerror("拍数错误", "第 %d 个字「%s」的拍数必须是大于 0 的数字" %
                                     (i + 1, r["text"]), parent=self._pitch_win)
                return
            items.append({"text": r["text"], "note": note, "beats": beats})
        try:
            bpm = float((self._pitch_bpm_var.get() or "120").strip())
            if bpm <= 0:
                raise ValueError
        except Exception:
            messagebox.showerror("BPM 错误", "BPM 必须是大于 0 的数字", parent=self._pitch_win)
            return
        prompt = self.prompt_box.get("1.0", "end")
        if "<d>" not in prompt:
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()
            lyric_line = self._pitch_lyrics.get("1.0", "end").strip().replace("\n", " ")
            self.prompt_box.insert("end", "\nThe character sings in time with the audio: <d>[Chinese] %s</d>" % lyric_line)
            self.prompt_box.see("end")
        voice_path = None
        if self._pitch_voice_var.get():
            if not self.voice_path:
                messagebox.showwarning("未选择角色音色", "先在主界面「角色音色」里选择参考音频，"
                                     "或取消勾选「用角色音色唱」", parent=self._pitch_win)
                return
            voice_path = self.voice_path
            self._pitch_status.set("正在让角色逐字朗读（tela --dub，约 1–2 分钟）…")
        else:
            self._pitch_status.set("正在合成（系统 TTS + 移调）…")
        self._pitch_btn_gen.configure(state="disabled")
        out_path = os.path.join(GUIDE_DIR, "lyrics_guide.wav")
        size_txt = self.size_var.get() if self.size_var.get() in SIZES else SIZES[0]
        threading.Thread(target=self._pitch_work,
                         args=(items, bpm, out_path, voice_path, size_txt), daemon=True).start()

    def _pitch_work(self, items, bpm, out_path, voice_path=None, voice_size="736x416"):
        try:
            if voice_path:
                self.root.after(0, self._pitch_log, "角色音色唱词：先生成逐字朗读音频，再逐字移调…")
            info = build_pitch_guide(
                items, bpm=bpm, out_path=out_path,
                log=lambda m: self.root.after(0, self._pitch_log, m),
                voice_path=voice_path, voice_size=voice_size,
            )
        except Exception as e:
            self.root.after(0, self._pitch_fail, e)
            return
        self.root.after(0, self._pitch_apply, info)

    def _pitch_log(self, msg):
        try:
            self._pitch_status.set(msg)
        except Exception:
            pass
        self.log(msg)

    def _pitch_fail(self, e):
        try:
            self._pitch_btn_gen.configure(state="normal")
            self._pitch_status.set("合成失败：" + str(e)[:120])
        except Exception:
            pass
        messagebox.showerror("合成失败", str(e), parent=self._pitch_win)

    def _pitch_apply(self, info):
        self.sing_guide_path = info["path"]
        dur = float(info["duration"])
        need = int(math.ceil(dur * 24.0 - 1e-6))
        pick = None
        for label, fs in sorted(DURATIONS, key=lambda x: int(x[1])):
            if int(fs) >= need:
                pick = (label, int(fs))
                break
        if pick is None:
            k = int(math.ceil((need - 5) / 17.0))
            frames = 17 * k + 5
            self.frames_var.set(str(frames))
            frames_txt = "%d 帧" % frames
            frames_int = frames
        else:
            self.frames_var.set(pick[0])
            frames_txt = pick[0]
            frames_int = pick[1]
        if self.mode_var.get().startswith("图片"):
            self.mode_var.set(MODES[0])
            self.on_mode_change()
        self.audio_var.set(AUDIO_SING)
        try:
            self._pitch_btn_gen.configure(state="normal")
            self._pitch_status.set("已套用：%s（%.2f 秒 → %s）" %
                                   (os.path.basename(info["path"]), dur, frames_txt))
        except Exception:
            pass
        self.log("唱词音轨已生成并套用：%s（%.2f 秒 → %d 帧，约 %.1f 秒）" %
                 (info["path"], dur, frames_int, frames_int / 24.0))

    def import_sing_wav(self):
        parent = self._pitch_win if (self._pitch_win is not None and self._pitch_win.winfo_exists()) else self.root
        p = filedialog.askopenfilename(
            title="选择角色歌声 / 唱词音轨 WAV（UtaiSynthesizer 导出）",
            filetypes=[("WAV 音频", "*.wav"), ("所有文件", "*.*")],
            parent=parent,
        )
        if not p:
            return
        try:
            with wave.open(p, "rb") as w:
                sr = w.getframerate() or 44100
                dur = w.getnframes() / float(sr)
                if w.getsampwidth() != 2:
                    raise ValueError("仅支持 16-bit PCM WAV")
        except Exception as e:
            messagebox.showerror("无法读取 WAV", "请选择 Utai 导出的标准 WAV 文件（16-bit PCM）：\n%s" % e,
                                 parent=parent)
            return
        if dur < 0.2:
            messagebox.showwarning("音频太短", "唱词音轨不足 0.2 秒，无法用于对口型", parent=parent)
            return
        self._pitch_apply({"path": p, "duration": dur})
        try:
            if self._pitch_status is not None:
                self._pitch_status.set("已导入歌声：%s（%.2f 秒 → %s 帧）" %
                                       (os.path.basename(p), dur, self.frames_var.get()))
        except Exception:
            pass
        self.log("已导入角色歌声/唱词音轨：%s（%.2f 秒）" % (p, dur))

    def polish_sing_wav(self):
        """轻润色（保留原音色）：只做微弱均衡、温和压缩与响度归一。
        不加颤音/回声滤镜，避免旧版那种电音感、发糊与相位拖尾。"""
        parent = self._pitch_win if (self._pitch_win is not None and self._pitch_win.winfo_exists()) else self.root
        p = filedialog.askopenfilename(
            title="选择要润色的人声 WAV（UtaiSynthesizer 导出的干声）",
            filetypes=[("WAV 音频", "*.wav"), ("所有文件", "*.*")],
            parent=parent,
        )
        if not p:
            return
        ff = self.find_ffmpeg_exe()
        if not ff:
            messagebox.showerror("找不到 ffmpeg",
                                 "润色需要本机有 ffmpeg.exe。请把 ffmpeg 加入 PATH，或用环境变量 TELA_FFMPEG 指定路径。",
                                 parent=parent)
            return
        base, _ext = os.path.splitext(p)
        out = base + "_polished.wav"
        if os.path.abspath(out).lower() == os.path.abspath(p).lower():
            out = base + "_polished2.wav"
        af = ("highpass=f=70,"
              "equalizer=f=180:t=q:w=1.0:g=1.0,"
              "equalizer=f=3200:t=q:w=1.2:g=-1.5,"
              "treble=g=0.8:f=9000,"
              "acompressor=threshold=-18dB:ratio=1.8:attack=15:release=200:makeup=1,"
              "loudnorm=I=-16:TP=-1.5:LRA=14,"
              "aresample=44100")
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", p,
               "-af", af, "-c:a", "pcm_s16le", out]
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if cp.returncode != 0:
                raise RuntimeError((cp.stderr or "").strip()[:800] or "ffmpeg 返回 %d" % cp.returncode)
            with wave.open(out, "rb") as w:
                sr = w.getframerate() or 44100
                dur = w.getnframes() / float(sr)
                if w.getsampwidth() != 2:
                    raise ValueError("润色结果不是 16-bit PCM WAV")
        except Exception as e:
            messagebox.showerror("润色失败", str(e), parent=parent)
            return
        self._pitch_apply({"path": out, "duration": dur})
        try:
            if self._pitch_status is not None:
                self._pitch_status.set("已润色并套用：%s（%.2f 秒 → %s 帧）" %
                                       (os.path.basename(out), dur, self.frames_var.get()))
        except Exception:
            pass
        self.log("人声已轻润色（弱均衡/温和压缩/响度归一，无颤音无回声）并套用：%s（%.2f 秒）" % (out, dur))

    def _frames_from_ui(self):
        v = (self.frames_var.get() or "").strip()
        if v in FRAME_BY_LABEL:
            return FRAME_BY_LABEL[v]
        if v.isdigit():
            return v
        return "73"

    # ---------- 角色预设（角色包 character.json） ----------
    def _char_file(self, pkg=None):
        return os.path.join(self._lib_pkg_dir(pkg), "character.json")

    def _char_load(self, pkg=None):
        f = self._char_file(pkg)
        if not os.path.exists(f):
            return {}
        try:
            with open(f, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _char_save(self, data, pkg=None):
        f = self._char_file(pkg)
        try:
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=1)
            return True
        except Exception:
            return False

    def _char_list(self):
        out = []
        for n in self._lib_packages():
            if os.path.exists(self._char_file(n)):
                out.append(n)
        return out

    def refresh_characters(self):
        vals = [CHAR_NONE] + self._char_list()
        cur = self.char_var.get()
        self.char_cb.configure(values=vals)
        if cur not in vals:
            self.char_var.set(CHAR_NONE)

    def _char_resolve(self, name, kind, pkg=None):
        name = (name or "").strip()
        if not name:
            return ""
        if os.path.isabs(name):
            return name if os.path.exists(name) else ""
        p = os.path.join(self._lib_pkg_dir(pkg), name)
        if os.path.exists(p):
            return p
        pool = self._lib_images(pkg) if kind == "image" else self._lib_voices(pkg)
        for q in pool:
            if os.path.basename(q) == os.path.basename(name):
                return q
        return ""

    def on_char_change(self, event=None):
        pkg = self.char_var.get()
        if not pkg or pkg == CHAR_NONE:
            if getattr(self, "multi_char_pkgs", None):
                self.multi_char_pkgs = []
                self.multi_voice_paths = []
                self.char_bindings = []
                self.log("已退出多角色模式")
            return
        self.apply_character(pkg)

    def apply_character(self, pkg):
        data = self._char_load(pkg)
        if not data:
            self.log("角色「%s」还没有预设（character.json）" % pkg)
            return
        self.multi_char_pkgs = []
        self.multi_voice_paths = []
        self.char_bindings = []
        imgs = [self._char_resolve(n, "image", pkg) for n in (data.get("refs") or [])]
        imgs = [p for p in imgs if p]
        if imgs:
            self.set_refs(imgs)
        else:
            self.clear_refs()
        v = self._char_resolve(data.get("voice", ""), "voice", pkg)
        if v:
            self.set_voice(v)
        else:
            self.clear_voice()
        ff = self._char_resolve(data.get("first_frame", ""), "image", pkg)
        lf = self._char_resolve(data.get("last_frame", ""), "image", pkg)
        self.first_frame_var.set(ff)
        self.last_frame_var.set(lf)
        if data.get("size") in SIZES:
            self.size_var.set(data["size"])
        # 唱词音轨已套用时，不让角色预设把音频选项/时长改回 generate 或预设时长
        sing_active = bool((self.sing_guide_path or "").strip()) and self.audio_var.get() == AUDIO_SING
        if data.get("duration") in DUR_LABELS and not sing_active:
            self.frames_var.set(data["duration"])
        if data.get("audio") in AUDIO and not sing_active:
            self.audio_var.set(data["audio"])
        # 角色约束放进隐性提示词：生成时才拼入，不占用提示词框
        hp = (data.get("hidden_prompt") or data.get("prompt") or "").strip()
        if hp:
            self.hidden_prompt = hp
            self._update_hidden_label()
        self.char_aliases = [str(a).strip() for a in (data.get("aliases") or []) if str(a).strip()]
        self.char_bindings = [(a, "<Subject 1>") for a in self.char_aliases]
        if data.get("mode") in MODES:
            self.mode_var.set(data["mode"])
            self.on_mode_change()
        self.log("已应用角色预设「%s」：参考图 %d 张，音色 %s%s" %
                 (pkg, len(imgs), ("已设" if v else "无"),
                  ("，隐性提示词 %d 字" % len(self.hidden_prompt)) if self.hidden_prompt else ""))

    def pick_multiple_characters(self):
        pkgs = self._char_list()
        if not pkgs:
            messagebox.showinfo("多角色", "还没有角色包：请先在素材库里建角色包（character.json）。")
            return
        win = tk.Toplevel(self.root)
        win.title("多角色预设")
        win.configure(bg=BG)
        win.geometry("%dx%d" % (int(560 * self.ds), int(380 * self.ds)))
        win.transient(self.root)
        win.grab_set()
        tk.Label(
            win,
            text="勾选要一起出现在画面里的角色。参考图会按顺序编号为 <Picture 1..N>，"
                 "每个角色的第一张参考图作为该角色主图；场景词里的角色名会自动替换为 <Subject N>。"
                 "非唱词模式会为每个角色附加各自的音色参考（<Audio N>）。",
            font=self._font("small"), bg=BG, fg=MUTED, justify="left", anchor="w",
            wraplength=int(520 * self.ds)).pack(fill="x", padx=int(14 * self.ds), pady=(int(12 * self.ds), int(6 * self.ds)))
        tvars = {}
        box = tk.Frame(win, bg=CARD)
        box.pack(fill="both", expand=True, padx=int(14 * self.ds), pady=(0, int(8 * self.ds)))
        for pkg in pkgs:
            d = self._char_load(pkg)
            name = d.get("name") or pkg
            var = tk.BooleanVar(value=pkg in self.multi_char_pkgs or (not self.multi_char_pkgs and self.char_var.get() == pkg))
            tvars[pkg] = var
            tk.Checkbutton(box, text="%s  (%s)" % (name, pkg), variable=var,
                           font=self._font("body"), bg=CARD, fg=TEXT, selectcolor=FIELD,
                           activebackground=CARD, activeforeground=TEXT, anchor="w").pack(fill="x", padx=int(10 * self.ds), pady=int(3 * self.ds))
        tip = tk.Label(win, text="场景写法示例：<Subject 1> (S1) says: <d>[Chinese] ……</d>  <Subject 2> (S2) replies: <d>[Chinese] ……</d>",
                       font=self._font("small"), bg=BG, fg=ACCENT, anchor="w", justify="left",
                       wraplength=int(520 * self.ds))
        tip.pack(fill="x", padx=int(14 * self.ds), pady=(0, int(6 * self.ds)))

        def ok():
            sel = [p for p in pkgs if tvars[p].get()]
            if len(sel) < 2:
                messagebox.showwarning("多角色", "至少勾选两个角色。", parent=win)
                return
            win.destroy()
            self.apply_multi_characters(sel)

        btns = tk.Frame(win, bg=BG)
        btns.pack(fill="x", padx=int(14 * self.ds), pady=(0, int(12 * self.ds)))
        self._btn(btns, "应用", ok, kind="primary").pack(side="right")
        self._btn(btns, "取消", win.destroy).pack(side="right", padx=(int(6 * self.ds), 0))

    def apply_multi_characters(self, pkgs):
        pkgs = [p for p in pkgs if p]
        if not pkgs:
            return
        if len(pkgs) == 1:
            self.char_var.set(pkgs[0])
            self.apply_character(pkgs[0])
            return
        refs, voices, defs, rets, audio_rets, bindings = [], [], [], [], [], []
        for idx, pkg in enumerate(pkgs, 1):
            data = self._char_load(pkg) or {}
            name = data.get("name") or pkg
            aliases = [str(a).strip() for a in (data.get("aliases") or []) if str(a).strip()]
            desc = (data.get("description") or "").strip() or name
            imgs = [self._char_resolve(n, "image", pkg) for n in (data.get("refs") or [])]
            imgs = [p for p in imgs if p]
            pics = []
            for p in imgs:
                refs.append(p)
                pics.append(len(refs))
            if pics:
                pic_ref = "from <Picture %d>" % pics[0]
                if len(pics) > 1:
                    pic_ref += " (additional views: %s)" % ", ".join("<Picture %d>" % n for n in pics[1:])
            else:
                pic_ref = "(no reference image)"
            v = self._char_resolve(data.get("voice", ""), "voice", pkg)
            audio_ref = ""
            if v:
                voices.append(v)
                audio_ref = "; voice timbre matches <Audio %d>" % len(voices)
            defs.append("<Subject %d>: %s, %s%s" % (idx, desc, pic_ref, audio_ref))
            if pics:
                rets.append("<Subject %d> (throughout [Shot 1]): appearance and identity fully_preserved from <Picture %d>; pose, clothing, props, camera and everything else in the scene are newly_generated." % (idx, pics[0]))
            else:
                rets.append("<Subject %d> (throughout [Shot 1]): appearance and identity fully_preserved." % idx)
            if audio_ref:
                audio_rets.append("<Audio %d> (throughout [Shot 1]): reference" % len(voices))
            for a in [name] + aliases:
                a = a.strip()
                if a:
                    bindings.append((a, "<Subject %d>" % idx))
        seen = set()
        uniq = []
        for a, t in sorted(bindings, key=lambda x: -len(x[0])):
            if a not in seen:
                seen.add(a)
                uniq.append((a, t))
        self.set_refs(refs)
        self.clear_voice()
        self.multi_char_pkgs = list(pkgs)
        self.multi_voice_paths = list(voices)
        self.char_bindings = uniq
        self.char_aliases = [a for a, _t in uniq]
        self.hidden_prompt = ("subject_definitions:\n" + "\n".join(defs) +
                              "\n\nretention_analysis:\n" + "\n".join(rets + audio_rets) +
                              "\n\nsummary:\n[reference generation] A short cinematic scene featuring the referenced characters.\n\n"
                              "detailed_description:\n[Shot 1] {{scene}}\n\n"
                              "overall_soundscape: Natural ambient sound of the scene.\n\n"
                              "non_diegetic_music: N/A")
        self._update_hidden_label()
        self.char_var.set(CHAR_NONE)
        names = [((self._char_load(p) or {}).get("name") or p) for p in pkgs]
        self.log("已应用多角色预设：%s；参考图 %d 张，音色 %d 个" %
                 (" + ".join(names), len(refs), len(voices)))

    # ---------- 隐性提示词 ----------
    def _update_hidden_label(self):
        n = len((self.hidden_prompt or "").strip())
        if n:
            self.hidden_label.configure(text="隐性提示词：已启用 %d 字（只在生成时拼接，不占提示词框）" % n)
        else:
            self.hidden_label.configure(text="隐性提示词：无")

    def clear_hidden_prompt(self):
        self.hidden_prompt = ""
        self._update_hidden_label()
        self.log("已清除隐性提示词")

    def edit_hidden_prompt(self):
        win = tk.Toplevel(self.root)
        win.title("隐性提示词（角色约束）")
        win.configure(bg=BG)
        win.geometry("%dx%d" % (int(760 * self.ds), int(520 * self.ds)))
        win.transient(self.root)
        tk.Label(
            win,
            text="这里的文字只在生成时拼入提示词，不显示在主界面提示词框。"
                 "可用 {{scene}} 代表提示词框里的内容（角色模板）；不写占位符则拼在提示词前面。",
            font=self._font("small"), bg=BG, fg=MUTED, justify="left", anchor="w",
            wraplength=int(720 * self.ds)).pack(fill="x", padx=int(14 * self.ds), pady=(int(10 * self.ds), int(6 * self.ds)))
        txt = tk.Text(win, wrap="word", font=self._font("body"), bg=FIELD, fg=TEXT,
                      insertbackground=TEXT, relief="flat", highlightthickness=1,
                      highlightbackground=BORDER, highlightcolor=ACCENT)
        txt.pack(fill="both", expand=True, padx=int(14 * self.ds), pady=(0, int(8 * self.ds)))
        txt.insert("1.0", self.hidden_prompt)
        pkg = self.char_var.get()

        def save():
            self.hidden_prompt = txt.get("1.0", "end").strip()
            if pkg and pkg != CHAR_NONE:
                cdata = self._char_load(pkg)
                if self.hidden_prompt:
                    cdata["hidden_prompt"] = self.hidden_prompt
                else:
                    cdata.pop("hidden_prompt", None)
                cdata.pop("prompt", None)
                self._char_save(cdata, pkg)
            self._update_hidden_label()
            win.destroy()
            self.log("隐性提示词已保存（%d 字）" % len(self.hidden_prompt))

        def load_default():
            d = self._char_load(pkg) if pkg and pkg != CHAR_NONE else {}
            txt.delete("1.0", "end")
            txt.insert("1.0", (d.get("hidden_prompt") or d.get("prompt") or "").strip())

        btns = tk.Frame(win, bg=BG)
        btns.pack(fill="x", padx=int(14 * self.ds), pady=(0, int(12 * self.ds)))
        self._btn(btns, "保存", save, kind="primary").pack(side="right")
        self._btn(btns, "取消", win.destroy).pack(side="right", padx=(int(6 * self.ds), 0))
        if pkg and pkg != CHAR_NONE:
            self._btn(btns, "恢复角色默认", load_default).pack(side="left")

    def _kb_set_hits(self, hits):
        """更新主界面的知识库命中提示（线程安全地只做文本更新）。"""
        self._kb_last_hits = list(hits or [])
        try:
            if not hits:
                self.kb_label.config(text="知识库：未命中（提示词里写“后空翻”“大笑”“忧郁地独舞”“2D动漫”“水墨”等会自动匹配动作/神态/舞蹈/运镜/方向/风格库；审美库始终自动加载）")
                return
            names = []
            for _cat, it, _m in hits:
                nm = str(it.get("name") or "")
                if nm and nm not in names:
                    names.append(nm)
            self.kb_label.config(text="知识库已命中：" + "、".join(names) + "（细化描述已自动追加到提交提示词）")
        except Exception:
            pass

    # ---------- 主体点名册（整段统计主体、防重复、多主体自动编号） ----------
    @staticmethod
    def _roster_parse_num(s):
        s = (s or "").strip()
        if not s:
            return 0
        if s.isdigit():
            return int(s)
        digits = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                  "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        if not all(ch in digits or ch == "十" for ch in s):
            return 0
        if "十" in s:
            a, b = s.split("十", 1)
            tens = digits.get(a, 1) if a else 1
            ones = digits.get(b, 0) if b else 0
            return tens * 10 + ones
        v = 0
        for ch in s:
            v = v * 10 + digits[ch]
        return v

    @staticmethod
    def _roster_join_tokens(tokens):
        tokens = [t for t in tokens if t]
        if not tokens:
            return ""
        if len(tokens) == 1:
            return tokens[0]
        return ", ".join(tokens[:-1]) + " and " + tokens[-1]

    def _roster_groups(self):
        """按当前角色预设/多角色绑定，得到每个基础主体的别名与显示名。"""
        bindings = list(getattr(self, "char_bindings", []) or [])
        if not bindings:
            bindings = [(a, "<Subject 1>") for a in getattr(self, "char_aliases", []) if a]
        order, amap = [], {}
        for a, t in bindings:
            if not a or not t or a == t:
                continue
            if t not in amap:
                amap[t] = []
                order.append(t)
            if a not in amap[t]:
                amap[t].append(a)
        mpkgs = list(getattr(self, "multi_char_pkgs", []) or [])
        groups = []
        for tok in order:
            m = re.search(r"(\d+)", tok)
            num = int(m.group(1)) if m else len(groups) + 1
            aliases = list(amap[tok])
            data = {}
            try:
                if mpkgs:
                    if 1 <= num <= len(mpkgs):
                        data = self._char_load(mpkgs[num - 1])
                else:
                    cur = self.char_var.get()
                    if cur and cur != CHAR_NONE:
                        data = self._char_load(cur)
            except Exception:
                data = {}
            for a in (data.get("aliases") or []):
                a = str(a).strip()
                if a and a not in aliases:
                    aliases.append(a)
            display = str(data.get("name") or aliases[0] if aliases else tok)
            groups.append({"token": tok, "num": num, "display": display,
                           "aliases": aliases, "data": data})
        return groups

    def _build_subject_roster(self, raw_text):
        """整段统计主体：支持 `两个灭霸`、`灭霸×3`、`灭霸（2）`、`第3个灭霸`。

        第 1 个实例沿用原有 `<Subject N>`；多出来的实例分配新的 `<Subject M>`。
        """
        groups = self._roster_groups()
        if not groups:
            return None
        chunks = re.split(r"(<d\b[^>]*>.*?</d>)", raw_text or "", flags=re.I | re.S)
        scan = "".join(chunks[0::2])   # 台词不算主体声明
        num_pat = r"(?:\d+|[零一二两三四五六七八九十]+)"
        used = []
        for g in groups:
            if g["num"] > 0:
                used.append(g["num"])
        next_n = (max(used) if used else 1) + 1
        out_groups = []
        for g in groups:
            aliases = sorted([a for a in g["aliases"] if a], key=len, reverse=True)
            if not aliases:
                continue
            counts = [1]
            idxs = set()
            for alias in aliases:
                ea = re.escape(alias)
                for pat in (ea + r"\s*[（(]\s*(\d+)\s*[）)]", ea + r"\s*#(\d+)"):
                    for m in re.finditer(pat, scan):
                        idxs.add(int(m.group(1)))
                pat = (r"第\s*[（(]?\s*(" + num_pat + r")\s*[）)]?\s*(?:个|位|名|只)?\s*" + ea)
                for m in re.finditer(pat, scan):
                    v = self._roster_parse_num(m.group(1))
                    if v > 0:
                        idxs.add(v)
                pat = (r"(?<!第)(" + num_pat + r")\s*(?:个|位|名|只|具|头|条|人)?\s*"
                       r"(?:不同的|独立的|相同的|一模一样的|一样的)?\s*" + ea)
                for m in re.finditer(pat, scan):
                    v = self._roster_parse_num(m.group(1))
                    if v > 0:
                        counts.append(v)
                for pat in (ea + r"\s*(?:[×xX*]|乘以)\s*(" + num_pat + r")",
                            ea + r"\s*(?:数量|个数)?\s*[为是:]?\s*(" + num_pat + r")\s*(?:个|位|名|只)"):
                    for m in re.finditer(pat, scan):
                        v = self._roster_parse_num(m.group(1))
                        if v > 0:
                            counts.append(v)
            count = max(counts)
            if idxs:
                count = max(count, max(idxs))
            count = max(1, min(count, 20))  # 上限防止异常提示词撑爆
            tokens = [g["token"]]
            for _k in range(2, count + 1):
                tokens.append("<Subject %d>" % next_n)
                next_n += 1
            mentioned = any(a in scan for a in aliases)
            out_groups.append({"token": g["token"], "display": g["display"],
                                "aliases": aliases, "data": g["data"],
                                "count": count, "tokens": tokens, "mentioned": mentioned})
        return {"groups": out_groups} if out_groups else None

    @staticmethod
    def _roster_all_tokens(roster):
        out = []
        for g in roster.get("groups", []):
            out.extend(g.get("tokens", []))
        return out

    def _roster_rewrite_text(self, text, roster):
        """把别名/计数/编号替换为主体 token，保留 <d>…</d> 台词正文。"""
        if not roster:
            return text or ""
        num_pat = r"(?:\d+|[零一二两三四五六七八九十]+)"
        parts = re.split(r"(<d\b[^>]*>.*?</d>)", text or "", flags=re.I | re.S)
        for i in range(0, len(parts), 2):
            s = parts[i]
            for g in roster.get("groups", []):
                aliases = sorted([a for a in g.get("aliases", []) if a], key=len, reverse=True)
                tokens = g.get("tokens") or []
                if not aliases or not tokens:
                    continue

                def _tok_of(num):
                    try:
                        n = int(num)
                    except Exception:
                        n = 1
                    return tokens[max(1, min(n, len(tokens))) - 1]

                toklist = self._roster_join_tokens(tokens)
                # 1) 序数 / 编号：第一个灭霸、灭霸（2）、灭霸#2
                for alias in aliases:
                    ea = re.escape(alias)
                    s = re.sub(r"第\s*[（(]?\s*(" + num_pat + r")\s*[）)]?\s*(?:个|位|名|只)?\s*" + ea,
                               lambda m: _tok_of(self._roster_parse_num(m.group(1))), s)
                    s = re.sub(ea + r"\s*[（(]\s*(\d+)\s*[）)]",
                               lambda m: _tok_of(m.group(1)), s)
                    s = re.sub(ea + r"\s*#(\d+)", lambda m: _tok_of(m.group(1)), s)
                # 2) 计数短语：两个灭霸 / 三个...
                for alias in aliases:
                    ea = re.escape(alias)
                    s = re.sub(r"(?<!第)(" + num_pat + r")\s*(?:个|位|名|只|具|头|条|人)?\s*"
                               r"(?:不同的|独立的|相同的|一模一样的|一样的)?\s*" + ea,
                               lambda m: toklist, s)
                # 3) 后缀计数：灭霸×3 / 灭霸 x 3 / 灭霸三个
                for alias in aliases:
                    ea = re.escape(alias)
                    s = re.sub(ea + r"\s*(?:[×xX*]|乘以)\s*(" + num_pat + r")",
                               lambda m: toklist, s)
                    s = re.sub(ea + r"\s*(?:数量|个数)?\s*[为是:]?\s*(" + num_pat + r")\s*(?:个|位|名|只)",
                               lambda m: toklist, s)
                # 4) 剩余无编号别名（含“灭霸们”）整体指向全部实例
                for alias in aliases:
                    ea = re.escape(alias)
                    s = re.sub(ea + r"们?", lambda m: toklist, s)
            parts[i] = s
        return "".join(parts)

    def _roster_extra_defs(self, roster):
        """为多出来的实例生成主体定义与保留约束。"""
        defs, rets = [], []
        for g in roster.get("groups", []):
            tokens = g.get("tokens") or []
            n = len(tokens)
            if n <= 1:
                continue
            base = tokens[0]
            display = g.get("display") or base
            desc = str((g.get("data") or {}).get("description") or display)
            for idx, tok in enumerate(tokens[1:], start=2):
                defs.append(
                    "%s: a separate, distinct individual (instance %d of %d) of %s, "
                    "visually identical to %s (same face, body type, age, outfit and identity: %s); "
                    "same reference identity as %s, standing as an independent physical person in the scene."
                    % (tok, idx, n, display, base, desc, base))
                rets.append(
                    "%s (throughout [Shot 1]): exact appearance, body and identity fully_preserved from the same "
                    "reference image(s) as %s; this is a separate individual instance %d of %d, never merged with "
                    "or duplicated into %s." % (tok, base, idx, n, base))
        return defs, rets

    def _roster_extra_clauses(self, roster):
        defs, rets = self._roster_extra_defs(roster)
        return "\n".join(defs), "\n".join(rets)

    def _roster_lock_clause(self, roster, active_tokens, carried_tokens=None):
        active = set(active_tokens or [])
        carried = set(carried_tokens or [])
        lines = []
        for g in roster.get("groups", []):
            tokens = g.get("tokens") or []
            n = len(tokens)
            display = g.get("display") or (g.get("aliases") or [""])[0]
            for idx, tok in enumerate(tokens, start=1):
                if tok not in active:
                    continue
                where = "carried over from the previous clip" if tok in carried else "active in this segment"
                if n == 1:
                    lines.append("- %s: %s, exactly 1 individual (%s); one single body, one face, one shadow."
                                 % (tok, display, where))
                else:
                    lines.append("- %s: %s instance %d of %d, exactly 1 individual (%s); a distinct clone, never merged."
                                 % (tok, display, idx, n, where))
        if not lines:
            return ""
        return ("SUBJECT ROSTER LOCK (this segment): The only allowed character instances are:\n"
                + "\n".join(lines) + "\n"
                "Keep exactly these subjects and counts; separate tokens are separate individuals. "
                "Do not create extra copies, twins, duplicate silhouettes or a second identical performer; "
                "do not drop, merge, replace or disappear any listed subject. "
                "The <Subject N> labels are identity bindings, not visible text: never render them or numbering on screen.")

    def _roster_mentioned(self, roster, raw_text):
        rw = self._roster_rewrite_text(raw_text, roster)
        return [t for t in self._roster_all_tokens(roster) if t in rw]

    def compose_prompt(self, user_text=None):
        user = (user_text if user_text is not None else
                self.prompt_box.get("1.0", "end")).strip()
        hidden = (self.hidden_prompt or "").strip()
        roster = getattr(self, "_roster_info", None)
        if roster:
            # 整段点名册：计数与编号先解析；台词 <d> 内不替换。
            user = self._roster_rewrite_text(user, roster)
            def_txt, ret_txt = self._roster_extra_clauses(roster)
            if hidden and def_txt:
                hidden2, ok = self._append_to_prompt_section(hidden, "subject_definitions", def_txt)
                hidden = hidden2 if ok else (hidden.rstrip() + "\n\nsubject_definitions:\n" + def_txt)
                hidden2, ok = self._append_to_prompt_section(hidden, "retention_analysis", ret_txt)
                hidden = hidden2 if ok else (hidden.rstrip() + "\n\nretention_analysis:\n" + ret_txt)
        else:
            bindings = list(getattr(self, "char_bindings", []) or [])
            if not bindings:
                bindings = [(a, "<Subject 1>") for a in getattr(self, "char_aliases", []) if a]
            # 角色别名（如“灭霸”）在拼接时绑定到对应的 <Subject N>；
            # 但 <d>…</d> 里是台词正文，不替换（否则台词里会念出标签或破坏读音）。
            parts = re.split(r"(<d>.*?</d>)", user, flags=re.I | re.S)
            for i in range(0, len(parts), 2):
                for alias, token in sorted(bindings, key=lambda x: -len(x[0])):
                    if alias and token and alias != token:
                        parts[i] = parts[i].replace(alias, token)
            user = "".join(parts)
        # 知识库（动作 / 神态）：只在非台词文本里匹配，并把细化描写追加到提交给模型的提示词里；
        # 台词正文不参与匹配，避免台词里的字眼误触动作条目。
        parts = re.split(r"(<d\b[^>]*>.*?</d>)", user, flags=re.I | re.S)
        kb_hits = []
        core_added = False
        for i in range(0, len(parts), 2):
            parts[i], hits = kb_apply(parts[i], include_core=not core_added)
            kb_hits.extend(hits)
            if any(_c == "aesthetics" and _m == "auto" for _c, _it, _m in hits):
                core_added = True
        user = "".join(parts)
        self._kb_set_hits(kb_hits)
        if not hidden:
            return user
        # 画面摘要不要重复完整场景（尤其台词）：否则 H3 会把同一句台词说两遍。
        # summary 改成中性的短句，完整场景/台词只保留在 detailed_description。
        def _neutral_summary(m):
            block = m.group(0)
            if "{{scene}}" not in block:
                return block
            return ("summary:\n[reference generation] A short cinematic scene featuring the referenced characters.\n\n")

        hidden = re.sub(r"(?ms)^summary:\s*\n.*?(?=^\w[\w ]*:\s*$|\Z)", _neutral_summary, hidden)
        if "{{scene}}" in hidden:
            return hidden.replace("{{scene}}", user)
        return hidden + ("\n\n" + user if user else "")

    def _ensure_sing_prompt(self, prompt):
        """强制音轨（唱词）模式下，把提示词改成明确的“跟音频演唱/对口型”指令。

        按 MiniMax-H3 指南：--audio <wav> 复用输入音轨时没有独立的 <Audio 1> 参考项，
        不要去生成语音，因此去掉 (S1) / <d> 标签，只写清楚“跟音频里的演唱对口型”。
        """
        p = prompt or ""
        # 去掉 <Audio 1> 的 retention 或说明整行（强制音轨不产生这个标签）
        p = re.sub(r"(?im)^\s*<Audio\s*1>[^\n]*\n?", "", p)
        # 去掉 (S1)/(S2) 等说话人标签；音轨里已有演唱，不需要模型生成语音
        p = re.sub(r"\s*\(S\d+\)\s*", " ", p)
        # <d> 标签和语言前缀不能用于强制音轨：保留歌词文字，只去掉标签
        p = re.sub(r"<d>\s*(?:\[[^\]]*\])?\s*", "", p, flags=re.I)
        p = re.sub(r"</d>", "", p, flags=re.I)
        # 不存在的 <Audio 1> 引用改成“音轨”
        p = re.sub(r"<Audio\s*\d+>", "the audio track", p, flags=re.I)
        # 常见的“说话/音色参考”措辞改成“跟音频里的演唱对口型”
        p = re.sub(r"speaking with the voice timbre of (?:the audio track|<Audio 1>)\s*,?\s*says?\s*:?",
                   "lip-syncing the vocal performance in the audio track, with the words:",
                   p, flags=re.I)
        p = re.sub(r"speaking with the voice timbre of (?:the audio track|<Audio 1>)",
                   "singing in sync with the audio track", p, flags=re.I)
        p = re.sub(r"\bspeaking\b", "singing", p, flags=re.I)
        p = re.sub(r"\bspeaks\b", "sings", p, flags=re.I)
        p = re.sub(r"\bsays\b", "sings", p, flags=re.I)
        # 防止重复添加（上一版生成的 clause 若存在先去掉）
        p = re.sub(r"\n?The subject sings in time with the audio track, lip-syncing every syllable clearly:.*?no subtitles\.",
                   "", p, flags=re.I | re.S)
        clause = ("The subject sings and lip-syncs the original vocal performance in the audio track; "
                  "lips, jaw and tongue visibly articulate every syllable in exact sync, and the mouth stays fully visible in frame.")
        if "lip-syncs the original vocal performance" not in p.lower():
            if "overall_soundscape:" in p:
                p = p.replace("overall_soundscape:", clause + "\n\noverall_soundscape:", 1)
            else:
                p = p.rstrip() + "\n" + clause
        return p

    SILENCE_CLAUSE = (
        "Dialogue lock: no character speaks and no spoken words are heard; do not lip-sync speech "
        "and do not add any voice lines. Non-verbal breathing, exhale and foley explicitly described "
        "in the prompt are allowed; otherwise keep mouths closed and still. The soundtrack is limited "
        "to ambient sound, foley and non-diegetic music."
    )
    SILENCE_SFX = (
        "The soundscape contains only ambient sound, foley and music; no spoken lines; "
        "requested non-verbal breaths and foley remain allowed."
    )

    @staticmethod
    def _append_to_prompt_section(text, section, clause):
        """把约束句追加到指定字段段落末尾（detailed_description / overall_soundscape）。"""
        pat = re.compile(r"(?m)^" + re.escape(section) + r":[ \t]*\n?")
        m = pat.search(text)
        if not m:
            return text, False
        nxt = re.compile(
            r"(?m)^(?:subject_definitions|retention_analysis|summary|detailed_description|"
            r"overall_soundscape|non_diegetic_music):")
        nm = nxt.search(text, m.end())
        end = nm.start() if nm else len(text)
        seg = text[:end].rstrip()
        rest = text[end:]
        if clause in seg:
            return text, True
        out = seg + "\n" + clause
        if rest:
            out += "\n\n" + rest.lstrip("\n")
        return out, True

    def _apply_silence_lock(self, prompt):
        """无 <d> 台词标记时，给提交给 H3 的提示词追加闭口/静音约束。

        H3 是 CFG 蒸馏模型（没有传统负向提示词/引导系数），所以把静音要求写进
        detailed_description 与 overall_soundscape，让模型以正向描述为准。
        """
        p = (prompt or "").replace("\r\n", "\n").replace("\r", "\n").rstrip()
        clause = self.SILENCE_CLAUSE
        sfx = self.SILENCE_SFX
        if clause in p and sfx in p:
            return p
        # 角色预设的隐性提示词里通常自带 “(S1), speaking with the voice timbre of <Audio 1>”
        # 之类的说话指令；没有 <d> 台词时必须一起清掉，否则会跟“闭口”约束打架。
        p = re.sub(r"\s*\((?:S|Speaker)\s*\d+\)\s*", " ", p, flags=re.I)
        p = re.sub(r"(?i)\s*,?\s*speaking\s+with\s+the\s+voice\s+timbre\s+of\s+<Audio\s*\d+>\s*,?",
                   ", ", p)
        p = re.sub(r"(?i)\s*,?\s*with\s+the\s+voice\s+timbre\s+of\s+<Audio\s*\d+>\s*,?", ", ", p)
        p = re.sub(r"(?i)\s*,?\s*(?:whose|his|her|its)\s+(?:speaking\s+)?voice\s+timbre\s+matches\s+<Audio\s*\d+>\s*,?",
                   ", ", p)
        p = re.sub(r"[ \t]+([,.;:])", r"\1", p)
        p = re.sub(r"\n{3,}", "\n\n", p)
        p, done = self._append_to_prompt_section(p, "detailed_description", clause)
        if not done:
            p = p + "\n\n" + clause
        p, done = self._append_to_prompt_section(p, "overall_soundscape", sfx)
        if not done:
            p = p + "\n\noverall_soundscape:\n" + sfx
        return p

    # ---------- 长视频智能续写（分段提示词 + 本地 VLM 尾帧识别） ----------
    def _split_long_prompt(self, prompt):
        parts = [p.strip() for p in re.split(r"\s*\|\|\s*", prompt or "") if p.strip()]
        return parts or [(prompt or "").strip()]

    def _strip_cut_marker(self, text):
        """识别段落开头的新镜头标记并把标记从提交文本中移除。
        支持 [新镜头]、【新镜头】、[新机位]、[新镜头位]、[cut] 等写法。
        带标记的分段表示新机位/新分镜：不使用上一段尾帧作首帧，也不做 --extend 续写。
        """
        pat = r"^\s*(?:\[|【)\s*(?:新镜头|新机位|新镜头位|换镜头|cut)\s*(?:\]|】)\s*"
        m = re.match(pat, text or "", flags=re.I)
        if m:
            return (text or "")[m.end():].strip(), True
        return (text or "").strip(), False

    def _continuation_clause(self, idx, total, caption=""):
        clause = (
            "CONTINUITY (segment %d of %d): The supplied continuation footage (previous clip tail) is the canonical "
            "visual starting point. For the opening frames, match the previous tail's subject identity, pose, limb "
            "and hand positions, prop placement, costume, lighting, grain and framing, and continue its in-progress "
            "motion with matching momentum; do not restart the action or introduce a second copy of any character. "
            "Preserve every existing character, subject and prop: same identity, appearance, outfit, count, scale "
            "and left-right relationships; existing elements must not disappear, duplicate or be replaced; only "
            "elements explicitly described in this segment may enter, and existing subjects react to them with "
            "believable physical cause and effect. Respect THIS segment's explicit description over generic "
            "continuity: if it explicitly calls for a camera move, angle change, cut, or a change of facing "
            "direction, carry it out smoothly and continuously from the previous view (showing every intermediate "
            "angle; never an instant flip or jump). Otherwise keep the previous framing, camera position, subject "
            "orientation and scale continuous. If this segment explicitly asks the subject to slow down, stop, "
            "breathe or pause, decelerate naturally and hold only as described; otherwise continue the motion "
            "without unrequested poses, restarts, loops or repeated actions. Keep one connected kinetic chain with "
            "natural acceleration and follow-through. Do not repeat dialogue or sound effects already delivered "
            "unless explicitly requested. Keep the same lighting, style and camera lens unless explicitly changed."
            % (idx, total)
        )
        cap = (caption or "").strip()
        if cap:
            clause += " State visible at the end of the previous clip: " + cap
        return clause

    def _add_continuation(self, base_prompt, idx, total, caption=""):
        clause = self._continuation_clause(idx, total, caption)
        p = (base_prompt or "").rstrip()
        p2, done = self._append_to_prompt_section(p, "detailed_description", clause)
        if not done:
            p2 = (p + "\n\n" + clause).strip()
        return p2

    def _scene_direction_clause(self, raw_text, idx, total, prev_caption="", cut=False, memory=None):
        """自动推理并生成场景记忆/方向/180°轴线/运镜意图约束（注入 detailed_description）。"""
        inf = infer_scene_direction(raw_text)
        base = (memory or {}).get("base") if isinstance(memory, dict) else None
        if not isinstance(base, dict):
            base = inf

        def _merge(*seqs):
            out = []
            for seq in seqs:
                for x in (seq or []):
                    if x and x not in out:
                        out.append(x)
            return out

        scene = _merge(base.get("scene"), inf.get("scene"))
        props = _merge(base.get("props"), inf.get("props"))
        light = _merge(base.get("light"), inf.get("light"))
        camera = _merge(inf.get("camera"), [])
        facing = _merge(inf.get("facing"), [])
        motion = _merge(inf.get("motion"), [])
        layout = _merge(inf.get("layout_cues"), [])
        ongoing = idx > 1
        new_scene = _is_new_scene(raw_text)
        if new_scene:
            base = inf
            scene = _merge(inf.get("scene"), [])
            props = _merge(inf.get("props"), [])
            light = _merge(inf.get("light"), [])
        parts = []
        bits = []
        if scene:
            bits.append("setting=" + ", ".join(scene[:10]))
        if props:
            bits.append("key props=" + ", ".join(props[:8]))
        if light:
            bits.append("light=" + ", ".join(light[:5]))
        if bits:
            if new_scene:
                parts.append(
                    "NEW SCENE & DIRECTION MEMORY (segment %d of %d): %s. This segment explicitly switches "
                    "to a new location/scene: establish the described environment freshly; do not carry over "
                    "or reuse background layout, props, light direction or screen sides from earlier scenes."
                    % (idx, total, "; ".join(bits)))
            else:
                parts.append(
                    "SCENE & DIRECTION MEMORY (segment %d of %d): %s. Keep the same world location, "
                    "background layout, weather, props and light direction from segment to segment unless "
                    "explicitly changed; never mirror, swap or invent left/right sides of the background."
                    % (idx, total, "; ".join(bits)))
        if prev_caption and not new_scene:
            cap = distill_tail_caption(prev_caption)
            if cap:
                parts.append("Previous tail spatial state (ground truth memory): " + cap)
        if layout:
            parts.append("Layout / screen-direction cues in this segment (keep these screen sides): " +
                         " | ".join('"' + c + '"' for c in layout[:3]))
        if camera:
            parts.append("Inferred camera intent for this segment: " + ", ".join(camera[:8]) + ".")
        if facing:
            parts.append("Detected facing / orientation: " + ", ".join(facing[:5]) + ".")
        if motion:
            parts.append("Detected movement / flow: " + ", ".join(motion[:6]) + ".")
        if cut:
            if new_scene:
                parts.append(
                    "This is a NEW SHOT AND A NEW SCENE / NEW LOCATION: perform the explicitly described "
                    "change of setting, angle and camera move as a clean cut; build the new location's "
                    "background layout, props, lighting and screen-direction conventions from this "
                    "segment's description; do not inherit the previous scene's layout or background. "
                    "Keep the subject's identity, outfit and props consistent, and do not duplicate the subject.")
            else:
                parts.append(
                    "This is a NEW SHOT from a different camera position: execute the explicitly described "
                    "angle and camera move as a clean cut inside the SAME continuous location; keep the same "
                    "background-side layout, light direction and screen-direction conventions unless this "
                    "segment explicitly reverses them. Do not mirror the world or swap background sides.")
        elif ongoing:
            parts.append(
                "Direction rules: obey the 180-degree axis; keep the camera on the same side unless an "
                "axis crossing is explicitly described (cross by a continuous visible arc). Match camera "
                "motion to the action and the subject's line of sight. Keep screen-left/right movement, "
                "eye-line, facing and background anchors consistent with the previous tail; never flip the "
                "image, reverse direction, teleport, or change the scene layout without an explicit instruction.")
        else:
            parts.append(
                "Direction rules: obey the 180-degree axis; keep the camera on the same side unless an "
                "axis crossing is explicitly described. Match camera motion to the action and line of "
                "sight. Keep screen-left/right movement, eye-line, facing and background anchors "
                "consistent throughout the video; never flip the image or change the scene layout "
                "without an explicit instruction.")
        if not camera and not facing and not motion:
            parts.append(
                "No camera, facing or direction change is explicitly specified: preserve the ongoing "
                "camera side, lens, framing scale, subject facing and screen direction; any movement "
                "continues along its current vector.")
        if new_scene:
            spatial_head = "SPATIAL DEPTH & 3D BLOCKING (new scene): Build a coherent three-dimensional world map for this new location."
        else:
            spatial_head = "SPATIAL DEPTH & 3D BLOCKING: Keep the established three-dimensional world map consistent with previous segments."
        parts.append(
            spatial_head + " Place subjects and key props at stable world positions in foreground, midground "
            "and background layers; keep the same ground plane, horizon height and vanishing point across "
            "shots. Camera movement must produce true parallax: near objects move more/faster than far ones "
            "in the consistent direction, and the camera never slides the whole world as a flat backdrop. "
            "Respect occlusion order (near occludes far); props and architecture must remain in place when "
            "off-screen and reappear naturally after a pan/turn — never disappear, teleport, cross through "
            "a surface, or change scale without cause. Anchor scale with fixed-size objects (tiles, steps, "
            "doorways, furniture, lanterns). Keep the main light direction, color temperature and contact "
            "shadows consistent; reflections/highlights shift plausibly with camera and light. Camera angle, "
            "lens and framing scale change only as explicitly described, and spatial relationships must "
            "remain legible and continuous through every move.")
        parts.append(
            "FAR-SHOT ANATOMY & FACE STABILITY: Every human figure must stay anatomically coherent even when "
            "small, distant, turned away or moving fast. Preserve one consistent head-to-body ratio (about "
            "7.5-8 heads for an adult), shoulder width, limb lengths and joint articulation; exactly two arms, "
            "two legs, two hands with natural five-finger silhouettes, no extra or fused limbs. The face must "
            "keep consistent skull shape and facial proportions: two symmetric eyes, one nose, one mouth, "
            "correct brow/cheekbone/jaw/chin structure, ears placed at eye-to-nose height; never melt, smear, "
            "duplicate or rewrite facial features as the camera pulls back. When the subject becomes smaller, "
            "scale the whole body proportionally and anchor identity by silhouette, hairline/hat, costume "
            "colors, posture and props; do not enlarge only the head or collapse the torso. Keep the spine, "
            "pelvis and feet aligned with the ground; if the camera moves away, preserve readable facial "
            "structure and costume color blocks rather than noise.")
        return " ".join(parts)

    def _ollama_model(self):
        try:
            with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=2) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            names = [str(m.get("name", "")) for m in (data.get("models") or [])]
        except Exception:
            return None
        for pref in VLM_MODELS:
            if pref in names:
                return pref
        for n in names:
            low = n.lower()
            if any(k in low for k in ("-vl", "vl:", "vision", "moondream", "llava")):
                return n
        return None

    def _vlm_describe_frame(self, img_path, timeout=180):
        model = self._ollama_model()
        if not model:
            return ""
        try:
            with open(img_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
        except Exception:
            return ""
        q = (
            "You are a continuity supervisor for an AI video. Describe the attached LAST FRAME "
            "factually and concisely in English (<=120 words). List: all visible characters/subjects "
            "with their count, appearance/outfit, EXACT position in frame (left/center/right, "
            "foreground/midground/background), facing direction and current pose/action; which way they "
            "are moving or looking (screen-left/right, toward/away from camera); important props and "
            "their screen position; setting layout (which scenery is on the left, right, far "
            "background), lighting direction and time of day; camera framing/angle. Do not guess "
            "story, do not add anything not visible."
        )
        payload = {
            "model": model, "prompt": q, "images": [b64], "stream": False,
            "keep_alive": 0, "options": {"temperature": 0.2, "num_predict": 260},
        }
        try:
            req = urllib.request.Request(
                OLLAMA_URL + "/api/generate",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            txt = (data.get("response") or "").strip()
            txt = re.sub(r"[#*_`]+", "", txt)
            txt = re.sub(r"\s+", " ", txt).strip()
            if len(txt) > 700:
                txt = txt[:700].rsplit(" ", 1)[0] + "…"
            return txt
        except Exception:
            return ""

    def browse_outdir(self):
        d = filedialog.askdirectory(initialdir=self.outdir_var.get() or DEFAULT_OUT)
        if d:
            self.outdir_var.set(d)

    def open_outdir(self):
        d = self.outdir_var.get().strip() or DEFAULT_OUT
        os.makedirs(d, exist_ok=True)
        try:
            os.startfile(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def find_ffmpeg_exe(self):
        cands = []
        env = (os.environ.get("TELA_FFMPEG") or "").strip()
        if env:
            cands.append(env)
        w = shutil.which("ffmpeg")
        if w:
            cands.append(w)
        la = os.environ.get("LOCALAPPDATA", "")
        if la:
            cands.extend(glob.glob(os.path.join(
                la, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "**", "ffmpeg.exe"), recursive=True))
        cands.append(r"C:\Users\21251\AppData\Local\Microsoft\WinGet\Packages"
                     r"\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin\ffmpeg.exe")
        for c in cands:
            if c and os.path.exists(c):
                return c
        return None

    def find_upscaler_exe(self):
        """Real-ESRGAN ncnn Vulkan（图片/视频 2x 超分）。可设 TELA_REALESRGAN 指定 exe。"""
        cands = []
        env = (os.environ.get("TELA_REALESRGAN") or "").strip()
        if env:
            cands.append(env)
        w = shutil.which("realesrgan-ncnn-vulkan")
        if w:
            cands.append(w)
        cands.extend([
            r"C:\MinimaxH3\tools\realesrgan-ncnn-vulkan\realesrgan-ncnn-vulkan.exe",
            os.path.join(APP_DIR, "tools", "realesrgan-ncnn-vulkan", "realesrgan-ncnn-vulkan.exe"),
            os.path.join(os.path.dirname(APP_DIR), "tools", "realesrgan-ncnn-vulkan", "realesrgan-ncnn-vulkan.exe"),
        ])
        for c in cands:
            if c and os.path.exists(c):
                return c
        return None

    def open_mix_dialog(self):
        """混音窗口：保留成片原有音轨（强制歌声），后期叠加 BGM/环境声/音效。"""
        ds = self.ds
        win = tk.Toplevel(self.root)
        win.title("混音 · 人声 + BGM / 环境声 / 音效")
        win.configure(bg=BG)
        win.geometry("%dx%d" % (int(900 * ds), int(600 * ds)))
        win.minsize(int(740 * ds), int(480 * ds))
        win.transient(self.root)

        top = tk.Frame(win, bg=BG)
        top.pack(fill="x", padx=int(14 * ds), pady=(int(12 * ds), int(2 * ds)))
        tk.Label(top, text="混音：保留成片原音轨，再叠加 BGM / 环境声 / 音效",
                 font=self._font("section"), bg=BG, fg=TEXT).pack(side="left")
        hint = ("源视频里的声音（例如强制导入的 Utai 歌声）会保留，下面最多 3 条额外音轨与它混合；"
                "视频流直接复制，不重编码。每轨可设音量（dB，负数降低）、起始秒数、是否循环（短 BGM 用）。"
                "输出为新的 mp4；需要 ffmpeg。")
        tk.Label(win, text=hint, font=self._font("small"), bg=BG, fg=MUTED, justify="left",
                 wraplength=int(850 * ds)).pack(fill="x", padx=int(14 * ds))

        def entry(parent, var, width=None, **kw):
            e = tk.Entry(parent, textvariable=var, font=self._font("combo"), bg=FIELD, fg=TEXT,
                         insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                         highlightcolor=ACCENT, highlightthickness=1, **kw)
            if width:
                e.configure(width=width)
            return e

        def pick_audio(var):
            p = filedialog.askopenfilename(
                parent=win, title="选择音频",
                filetypes=[("音频文件", "*.wav *.mp3 *.flac *.m4a *.ogg *.aac *.opus *.wma"),
                           ("所有文件", "*.*")])
            if p:
                var.set(p)

        def pick_video():
            p = filedialog.askopenfilename(
                parent=win, title="选择源视频",
                filetypes=[("视频", "*.mp4 *.mov *.mkv"), ("所有文件", "*.*")])
            if p:
                src_var.set(p)

        default_src = getattr(self, "_render_outfile", "") or ""
        if not default_src or not os.path.exists(default_src):
            d = self.outdir_var.get().strip() or DEFAULT_OUT
            try:
                vids = [os.path.join(d, f) for f in os.listdir(d)
                        if f.lower().endswith((".mp4", ".mov", ".mkv"))]
                vids.sort(key=os.path.getmtime, reverse=True)
                default_src = vids[0] if vids else ""
            except Exception:
                default_src = ""
        src_var = tk.StringVar(value=default_src)

        srow = tk.Frame(win, bg=BG)
        srow.pack(fill="x", padx=int(14 * ds), pady=(int(10 * ds), int(6 * ds)))
        tk.Label(srow, text="源视频", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        entry(srow, src_var).pack(side="left", fill="x", expand=True, padx=(int(6 * ds), int(6 * ds)))
        self._btn(srow, "浏览…", pick_video).pack(side="left")

        tracks = []
        for i in range(3):
            row = tk.Frame(win, bg=BG)
            row.pack(fill="x", padx=int(14 * ds), pady=(int(4 * ds), 0))
            tk.Label(row, text="音轨 %d" % (i + 1), width=6, anchor="w", font=self._font("small"),
                     bg=BG, fg=MUTED).pack(side="left")
            pvar = tk.StringVar()
            vvar = tk.StringVar(value="-12")
            stvar = tk.StringVar(value="0")
            lvar = tk.BooleanVar(value=True)
            entry(row, pvar).pack(side="left", fill="x", expand=True, padx=(int(4 * ds), int(4 * ds)))
            self._btn(row, "浏览…", lambda v=pvar: pick_audio(v)).pack(side="left")
            tk.Label(row, text="音量", font=self._font("small"), bg=BG, fg=MUTED).pack(
                side="left", padx=(int(8 * ds), int(2 * ds)))
            entry(row, vvar, width=5).pack(side="left")
            tk.Label(row, text="dB", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
            tk.Label(row, text="起始", font=self._font("small"), bg=BG, fg=MUTED).pack(
                side="left", padx=(int(8 * ds), int(2 * ds)))
            entry(row, stvar, width=5).pack(side="left")
            tk.Label(row, text="秒", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
            tk.Checkbutton(row, text="循环", variable=lvar, font=self._font("small"), bg=BG, fg=TEXT,
                           activebackground=BG, activeforeground=TEXT, selectcolor=CARD,
                           highlightthickness=0).pack(side="left", padx=(int(8 * ds), 0))
            tracks.append((pvar, vvar, stvar, lvar))

        brow = tk.Frame(win, bg=BG)
        brow.pack(fill="x", padx=int(14 * ds), pady=(int(14 * ds), int(10 * ds)))
        status = tk.StringVar(value="")

        def do_mix():
            ff = self.find_ffmpeg_exe()
            if not ff:
                messagebox.showerror("缺少 ffmpeg", "找不到 ffmpeg.exe。可将 ffmpeg 加入 PATH，或设置环境变量 TELA_FFMPEG。", parent=win)
                return
            src = src_var.get().strip()
            if not src or not os.path.exists(src):
                messagebox.showwarning("源视频", "请选择存在的源视频（mp4）。", parent=win)
                return
            extras = []
            for i, (pvar, vvar, stvar, lvar) in enumerate(tracks):
                p = pvar.get().strip()
                if not p:
                    continue
                if not os.path.exists(p):
                    messagebox.showwarning("音轨 %d" % (i + 1), "找不到音频：%s" % p, parent=win)
                    return
                try:
                    db = float((vvar.get() or "0").strip())
                    st = float((stvar.get() or "0").strip())
                except ValueError:
                    messagebox.showwarning("参数", "音轨 %d 的音量/起始秒必须是数字。" % (i + 1), parent=win)
                    return
                extras.append((p, db, max(0.0, st), bool(lvar.get())))
            if not extras:
                messagebox.showwarning("没有音轨", "至少选择一条额外音轨（BGM / 环境声 / 音效）。", parent=win)
                return
            out = filedialog.asksaveasfilename(
                parent=win, title="混音输出另存为",
                initialdir=os.path.dirname(src) or DEFAULT_OUT,
                initialfile=os.path.splitext(os.path.basename(src))[0] + "_mixed.mp4",
                defaultextension=".mp4", filetypes=[("MP4 视频", "*.mp4")])
            if not out:
                return
            if os.path.abspath(out) == os.path.abspath(src):
                messagebox.showerror("输出路径", "输出文件不能覆盖源视频，请换一个名字。", parent=win)
                return
            cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", src]
            for p, db, st, loop in extras:
                if loop:
                    cmd += ["-stream_loop", "-1"]
                cmd += ["-i", p]
            parts = ["[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[base]"]
            labels = ["[base]"]
            for j, (p, db, st, loop) in enumerate(extras):
                c = "[%d:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo" % (j + 1)
                if db != 0:
                    c += ",volume=%.2fdB" % db
                if st > 0:
                    c += ",adelay=%d:all=1" % int(round(st * 1000))
                c += "[a%d]" % j
                parts.append(c)
                labels.append("[a%d]" % j)
            parts.append("".join(labels) + "amix=inputs=%d:duration=first:dropout_transition=0:normalize=0[mix]" % (1 + len(extras)))
            cmd += ["-filter_complex", ";".join(parts), "-map", "0:v:0", "-map", "[mix]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
            self.log("$ " + " ".join(cmd))
            status.set("混音中…")
            mix_btn.configure(state="disabled")

            def work():
                try:
                    r = subprocess.run(cmd, creationflags=CREATE_NO_WINDOW, capture_output=True,
                                       text=True, encoding="utf-8", errors="replace")
                    if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
                        def ok():
                            try:
                                mix_btn.configure(state="normal")
                            except Exception:
                                pass
                            status.set("完成 ✓")
                            self.log("✓ 混音完成: %s (%d KB)" % (out, os.path.getsize(out) // 1024))
                            messagebox.showinfo("混音完成", "已生成：\n%s" % out, parent=self.root)
                        self.root.after(0, ok)
                    else:
                        err = ((r.stderr or r.stdout) or "").strip()[-1200:]

                        def fail():
                            try:
                                mix_btn.configure(state="normal")
                            except Exception:
                                pass
                            status.set("失败")
                            self.log("[混音失败] " + (err or "ffmpeg 返回错误"))
                            messagebox.showerror("混音失败", err or "ffmpeg 返回错误", parent=self.root)
                        self.root.after(0, fail)
                except Exception as e:
                    err = str(e)

                    def fail2():
                        try:
                            mix_btn.configure(state="normal")
                        except Exception:
                            pass
                        status.set("失败")
                        self.log("[混音失败] " + err)
                        messagebox.showerror("混音失败", err, parent=self.root)
                    self.root.after(0, fail2)

            threading.Thread(target=work, daemon=True).start()

        mix_btn = self._btn(brow, "开始混音并另存为…", do_mix, kind="primary")
        mix_btn.pack(side="left")
        tk.Label(brow, textvariable=status, font=self._font("small"), bg=BG, fg=OK).pack(
            side="left", padx=int(10 * ds))

    # ---------- 素材库（本地库 / 角色包 + 在线导入） ----------
    def _lib_pkg_dir(self, pkg=None):
        name = (pkg or "").strip()
        if not name or name == "默认库":
            return LIB_DIR
        return os.path.join(LIB_DIR, name)

    def _lib_packages(self):
        names = ["默认库"]
        try:
            if os.path.isdir(LIB_DIR):
                for n in sorted(os.listdir(LIB_DIR)):
                    p = os.path.join(LIB_DIR, n)
                    if not os.path.isdir(p) or n.lower() == "images":
                        continue
                    if (os.path.exists(os.path.join(p, "prompts.json"))
                            or os.path.isdir(os.path.join(p, "images"))
                            or os.path.isdir(os.path.join(p, "voices"))):
                        names.append(n)
        except Exception:
            pass
        return names

    def _lib_load(self, pkg=None):
        d = self._lib_pkg_dir(pkg)
        os.makedirs(os.path.join(d, "images"), exist_ok=True)
        pj = os.path.join(d, "prompts.json")
        prompts = []
        if os.path.exists(pj):
            try:
                with open(pj, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data = data.get("prompts", [])
                if isinstance(data, list):
                    for it in data:
                        if isinstance(it, dict) and it.get("text"):
                            prompts.append({"name": str(it.get("name") or ""), "text": str(it["text"])})
            except Exception:
                pass
        return prompts

    def _lib_save(self, prompts, pkg=None):
        d = self._lib_pkg_dir(pkg)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "prompts.json"), "w", encoding="utf-8") as f:
            json.dump(prompts, f, ensure_ascii=False, indent=1)

    def _lib_images(self, pkg=None):
        d = self._lib_pkg_dir(pkg)
        out = []
        for sub in (os.path.join(d, "images"), d):
            if os.path.isdir(sub):
                for fn in sorted(os.listdir(sub)):
                    p = os.path.join(sub, fn)
                    if os.path.isfile(p) and fn.lower().endswith(IMG_EXTS):
                        if p not in out:
                            out.append(p)
        return out

    def _lib_add_image_file(self, src, pkg=None):
        imgs = os.path.join(self._lib_pkg_dir(pkg), "images")
        os.makedirs(imgs, exist_ok=True)
        base = os.path.basename(src)
        dst = os.path.join(imgs, base)
        stem, e2 = os.path.splitext(base)
        i = 1
        while os.path.exists(dst):
            try:
                if os.path.getsize(dst) == os.path.getsize(src):
                    return dst
            except Exception:
                pass
            dst = os.path.join(imgs, "%s_%d%s" % (stem, i, e2))
            i += 1
        shutil.copy2(src, dst)
        return dst

    def _lib_voices(self, pkg=None):
        d = self._lib_pkg_dir(pkg)
        out = []
        for sub in (os.path.join(d, "voices"), d):
            if os.path.isdir(sub):
                for fn in sorted(os.listdir(sub)):
                    p = os.path.join(sub, fn)
                    if os.path.isfile(p) and fn.lower().endswith(VOICE_EXTS) and p not in out:
                        out.append(p)
        return out

    def _lib_add_voice_file(self, src, pkg=None):
        vos = os.path.join(self._lib_pkg_dir(pkg), "voices")
        os.makedirs(vos, exist_ok=True)
        base = os.path.basename(src)
        dst = os.path.join(vos, base)
        stem, e2 = os.path.splitext(base)
        i = 1
        while os.path.exists(dst):
            try:
                if os.path.getsize(dst) == os.path.getsize(src):
                    return dst
            except Exception:
                pass
            dst = os.path.join(vos, "%s_%d%s" % (stem, i, e2))
            i += 1
        shutil.copy2(src, dst)
        return dst

    def _lib_pkg_voice(self, pkg=None):
        """角色包专属音色：voices/voice.txt 记录文件名"""
        d = self._lib_pkg_dir(pkg)
        f = os.path.join(d, "voices", "voice.txt")
        if not os.path.exists(f):
            return ""
        try:
            name = open(f, "r", encoding="utf-8").read().strip()
        except Exception:
            return ""
        if not name:
            return ""
        p = name if os.path.isabs(name) else os.path.join(d, "voices", name)
        return p if os.path.exists(p) else ""

    def _lib_set_pkg_voice(self, pkg, path):
        d = self._lib_pkg_dir(pkg)
        vos = os.path.join(d, "voices")
        os.makedirs(vos, exist_ok=True)
        with open(os.path.join(vos, "voice.txt"), "w", encoding="utf-8") as f:
            f.write(os.path.basename(path))

    def _lib_import_url(self, url, pkg=None):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            data = r.read(64 * 1024 * 1024)
        obj = None
        if "json" in ctype or url.lower().split("?")[0].endswith(".json") or data[:1] in (b"[", b"{"):
            try:
                obj = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                obj = None
        if obj is not None:
            if isinstance(obj, dict):
                obj = obj.get("prompts") or obj.get("items") or obj.get("data") or []
            prompts = self._lib_load(pkg)
            n = 0
            if isinstance(obj, list):
                for it in obj:
                    if isinstance(it, dict):
                        text = it.get("text") or it.get("prompt") or it.get("content") or ""
                        name = it.get("name") or it.get("title") or ""
                        if text:
                            prompts.append({"name": str(name), "text": str(text)})
                            n += 1
                    elif isinstance(it, str) and it.strip():
                        prompts.append({"name": it.strip()[:20], "text": it.strip()})
                        n += 1
            if n:
                self._lib_save(prompts, pkg)
                return "已从链接导入 %d 条提示词" % n
        ext = ""
        for e in IMG_EXTS:
            if url.lower().split("?")[0].endswith(e):
                ext = e
                break
        if not ext and "image" not in ctype:
            raise ValueError("链接内容既不是 JSON 提示词库，也不是图片")
        if not ext:
            if "png" in ctype:
                ext = ".png"
            elif "jpeg" in ctype or "jpg" in ctype:
                ext = ".jpg"
            elif "webp" in ctype:
                ext = ".webp"
            else:
                ext = ".png"
        base = os.path.basename(url.split("?")[0]) or "image"
        base = "".join(ch for ch in base if ch not in '\\/:*?"<>|') or "image"
        if not base.lower().endswith(ext):
            base += ext
        imgs = os.path.join(self._lib_pkg_dir(pkg), "images")
        os.makedirs(imgs, exist_ok=True)
        dst = os.path.join(imgs, base)
        stem, e2 = os.path.splitext(base)
        i = 1
        while os.path.exists(dst):
            dst = os.path.join(imgs, "%s_%d%s" % (stem, i, e2))
            i += 1
        with open(dst, "wb") as f:
            f.write(data)
        return "已导入图片: " + os.path.basename(dst)

    def _lib_new_package(self, name):
        name = "".join(ch for ch in (name or "").strip() if ch not in '\\/:*?"<>|').strip()
        if not name or name == "默认库":
            return None
        d = self._lib_pkg_dir(name)
        os.makedirs(os.path.join(d, "images"), exist_ok=True)
        os.makedirs(os.path.join(d, "voices"), exist_ok=True)
        pj = os.path.join(d, "prompts.json")
        if not os.path.exists(pj):
            with open(pj, "w", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False)
        return name

    def _lib_copy_folder(self, src):
        """把一个文件夹（prompts.json + 图片）作为角色包复制进库"""
        name = self._lib_new_package(os.path.basename(os.path.normpath(src)))
        if not name:
            return None
        pj = os.path.join(src, "prompts.json")
        if os.path.exists(pj):
            try:
                with open(pj, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data = data.get("prompts", [])
                if isinstance(data, list):
                    prompts = self._lib_load(name)
                    for it in data:
                        if isinstance(it, dict) and it.get("text"):
                            prompts.append({"name": str(it.get("name") or ""), "text": str(it["text"])})
                        elif isinstance(it, str) and it.strip():
                            prompts.append({"name": it.strip()[:20], "text": it.strip()})
                    self._lib_save(prompts, name)
            except Exception:
                pass
        for root, _dirs, files in os.walk(src):
            for fn in files:
                if fn.lower().endswith(IMG_EXTS):
                    try:
                        self._lib_add_image_file(os.path.join(root, fn), name)
                    except Exception:
                        pass
                elif fn.lower().endswith(VOICE_EXTS):
                    try:
                        self._lib_add_voice_file(os.path.join(root, fn), name)
                    except Exception:
                        pass
        # 角色包的专属音色标记
        src_v = os.path.join(src, "voices", "voice.txt")
        if os.path.exists(src_v):
            try:
                txt = open(src_v, "r", encoding="utf-8").read().strip()
                if txt:
                    with open(os.path.join(self._lib_pkg_dir(name), "voices", "voice.txt"), "w",
                              encoding="utf-8") as f:
                        f.write(os.path.basename(txt))
            except Exception:
                pass
        else:
            vs = self._lib_voices(name)
            if len(vs) == 1:
                self._lib_set_pkg_voice(name, vs[0])
        # 角色预设随包一起导入（内部路径存的是文件名，复制到 images/ voices/ 后可自动解析）
        src_char = os.path.join(src, "character.json")
        if os.path.exists(src_char):
            try:
                with open(src_char, "r", encoding="utf-8") as f:
                    cdata = json.load(f)
                if isinstance(cdata, dict):
                    self._char_save(cdata, name)
            except Exception:
                pass
        return name

    def open_knowledge_library(self):
        """动作库 / 神态库 / 舞蹈库管理：选中条目后可以把细化描写插入提示词或把配图设为参考图。"""
        old = getattr(self, "_kb_win", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    return
            except Exception:
                pass
        os.makedirs(KB_DIR, exist_ok=True)
        os.makedirs(KB_IMAGES, exist_ok=True)
        ds = self.ds
        win = tk.Toplevel(self.root)
        self._kb_win = win
        win.title("知识库 · 动作库 / 神态库 / 舞蹈库 / 运镜库 / 方向库 / 风格库 / 人体结构")
        win.configure(bg=BG)
        win.geometry("%dx%d" % (int(1100 * ds), int(720 * ds)))
        win.minsize(int(880 * ds), int(560 * ds))
        win.transient(self.root)
        state = {"items": [], "sel": None, "cat": KB_CATS[0][1]}

        top = tk.Frame(win, bg=BG)
        top.pack(fill="x", padx=int(12 * ds), pady=(int(10 * ds), int(6 * ds)))
        tk.Label(top, text="类别", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        label_by_key = {k: l for l, k in KB_CATS}
        key_by_label = {l: k for l, k in KB_CATS}
        cat_var = tk.StringVar(value=KB_CATS[0][0])
        cat_cb = self._combo(top, cat_var, [l for l, _k in KB_CATS], 10)
        cat_cb.pack(side="left", padx=(int(6 * ds), int(10 * ds)))
        b_new = self._btn(top, "新增条目", None)
        b_new.pack(side="left", padx=(0, int(6 * ds)))
        b_save = self._btn(top, "保存条目", None, kind="primary")
        b_save.pack(side="left", padx=(0, int(6 * ds)))
        b_del = self._btn(top, "删除条目", None, kind="danger")
        b_del.pack(side="left", padx=(0, int(6 * ds)))
        b_use = self._btn(top, "插入提示词到主框", None)
        b_use.pack(side="left", padx=(0, int(6 * ds)))
        self._btn(top, "打开知识库文件夹", lambda: os.startfile(KB_DIR)).pack(side="left")
        tk.Label(top, text="（改完记得先「保存条目」）", font=self._font("small"), bg=BG, fg=MUTED).pack(
            side="left", padx=(int(10 * ds), 0))

        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=int(12 * ds), pady=(0, int(8 * ds)))
        lwrap = tk.Frame(body, bg=FIELD, highlightbackground=BORDER, highlightthickness=1)
        lwrap.pack(side="left", fill="y")
        lb = tk.Listbox(lwrap, width=34, bg=FIELD, fg=TEXT, selectbackground=ACCENT,
                        selectforeground="#06101f", font=self._font("body"), relief="flat",
                        highlightthickness=0, activestyle="none")
        sb = tk.Scrollbar(lwrap, command=lb.yview, troughcolor="#140f18", bg=CARD2,
                          activebackground=ACCENT, width=12)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="y")

        form = tk.Frame(body, bg=BG)
        form.pack(side="left", fill="both", expand=True, padx=(int(10 * ds), 0))
        name_var = tk.StringVar()
        alias_var = tk.StringVar()
        dur_var = tk.StringVar()
        r0 = tk.Frame(form, bg=BG)
        r0.pack(fill="x", pady=(0, int(6 * ds)))
        tk.Label(r0, text="名称", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        tk.Entry(r0, textvariable=name_var, font=self._font("body"), bg=FIELD, fg=TEXT,
                 insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                 highlightcolor=ACCENT, highlightthickness=1).pack(side="left", fill="x",
                                                                    expand=True, padx=(int(6 * ds), int(8 * ds)))
        tk.Label(r0, text="建议时长", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        tk.Entry(r0, textvariable=dur_var, width=9, font=self._font("body"), bg=FIELD, fg=TEXT,
                 insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                 highlightcolor=ACCENT, highlightthickness=1).pack(side="left", padx=(int(6 * ds), 0))
        r1 = tk.Frame(form, bg=BG)
        r1.pack(fill="x", pady=(0, int(6 * ds)))
        tk.Label(r1, text="别名", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        tk.Entry(r1, textvariable=alias_var, font=self._font("body"), bg=FIELD, fg=TEXT,
                 insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                 highlightcolor=ACCENT, highlightthickness=1).pack(side="left", fill="x", expand=True,
                                                                    padx=(int(6 * ds), int(8 * ds)))
        tk.Label(r1, text="多个别名用逗号分隔", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")

        r2 = tk.Frame(form, bg=BG)
        r2.pack(fill="both", expand=True)
        tk.Label(r2, text="细化提示词（命中后自动追加到提交给模型的 prompt，不占用主界面提示词框）",
                 font=self._font("small"), bg=BG, fg=MUTED, anchor="w").pack(fill="x")
        detail_box = tk.Text(r2, height=12, wrap="word", font=self._font("body"), bg=FIELD, fg=TEXT,
                             insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                             highlightthickness=1, padx=8, pady=6)
        detail_box.pack(fill="both", expand=True, pady=(int(4 * ds), int(8 * ds)))

        r3 = tk.Frame(form, bg=BG)
        r3.pack(fill="x")
        tk.Label(r3, text="配图（可选，用于参考图）", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        b_addimg = self._btn(r3, "添加图片…", None)
        b_addimg.pack(side="left", padx=(int(8 * ds), int(4 * ds)))
        b_delimg = self._btn(r3, "移除图片", None)
        b_delimg.pack(side="left", padx=(0, int(4 * ds)))
        b_refimg = self._btn(r3, "设为参考图", None)
        b_refimg.pack(side="left")
        imgs_lb = tk.Listbox(form, height=4, bg=FIELD, fg=TEXT, selectbackground=ACCENT,
                             selectforeground="#06101f", font=self._font("small"), relief="flat",
                             highlightthickness=0, activestyle="none")
        imgs_lb.pack(fill="x", pady=(int(4 * ds), int(6 * ds)))

        hint = tk.Label(win, text="", anchor="w", font=self._font("small"), bg=BG, fg=MUTED)
        hint.pack(fill="x", padx=int(12 * ds), pady=(0, int(8 * ds)))

        def cur_items():
            return state["items"]

        def set_images_lb():
            imgs_lb.delete(0, "end")
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                return
            for rel in cur_items()[sel].get("images", []) or []:
                imgs_lb.insert("end", str(rel))

        def load_selected():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                name_var.set("")
                alias_var.set("")
                dur_var.set("")
                detail_box.delete("1.0", "end")
                set_images_lb()
                return
            it = cur_items()[sel]
            name_var.set(str(it.get("name") or ""))
            alias_var.set("，".join(str(a) for a in (it.get("aliases") or [])))
            dur_var.set(str(it.get("duration_hint") or ""))
            detail_box.delete("1.0", "end")
            detail_box.insert("1.0", str(it.get("detail") or ""))
            set_images_lb()

        def refresh_list(sel=None):
            lb.delete(0, "end")
            for it in cur_items():
                lb.insert("end", str(it.get("name") or "（未命名）"))
            if sel is not None and 0 <= sel < len(cur_items()):
                lb.selection_set(sel)
                lb.see(sel)
                state["sel"] = sel
            load_selected()

        def load_cat():
            key = key_by_label.get(cat_var.get(), KB_CATS[0][1])
            state["cat"] = key
            state["items"] = kb_load(key)
            state["sel"] = None
            refresh_list()
            hint.configure(text="当前类别：%s    条目 %d 条（本地 JSON：%s）" %
                                (cat_var.get(), len(cur_items()), os.path.join(KB_DIR, key + ".json")))

        def save_current():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                messagebox.showinfo("知识库", "请先在左侧选中一个条目。", parent=win)
                return
            it = cur_items()[sel]
            it["name"] = name_var.get().strip()
            aliases = [a.strip() for a in re.split(r"[,，、;\n]+", alias_var.get()) if a.strip()]
            it["aliases"] = aliases
            it["duration_hint"] = dur_var.get().strip()
            it["detail"] = detail_box.get("1.0", "end").strip()
            kb_save(state["cat"], cur_items())
            refresh_list(sel)
            hint.configure(text="已保存：%s（%s）" % (it.get("name") or "", os.path.basename(state["cat"])))
            self.log("知识库已保存：%s / %s" % (cat_var.get(), it.get("name") or ""))

        def new_item():
            cur_items().append({"name": "新条目", "aliases": [], "detail": "", "duration_hint": "", "images": []})
            kb_save(state["cat"], cur_items())
            refresh_list(len(cur_items()) - 1)

        def del_item():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                return
            nm = cur_items()[sel].get("name") or ""
            if not messagebox.askyesno("知识库", "删除条目「%s」？" % nm, parent=win):
                return
            cur_items().pop(sel)
            kb_save(state["cat"], cur_items())
            state["sel"] = None
            refresh_list()

        def insert_prompt():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                return
            detail = str(cur_items()[sel].get("detail") or "").strip()
            if not detail:
                return
            cur = self.prompt_box.get("1.0", "end").strip()
            self.prompt_box.delete("1.0", "end")
            self.prompt_box.insert("1.0", (cur + ("\n" if cur else "") + detail).strip())

        def add_images():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                messagebox.showinfo("知识库", "请先选中条目。", parent=win)
                return
            paths = filedialog.askopenfilenames(parent=win, title="选择知识库配图",
                                                filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp")])
            if not paths:
                return
            it = cur_items()[sel]
            imgs = list(it.get("images") or [])
            for src in paths:
                try:
                    base = os.path.basename(src)
                    stem, ext = os.path.splitext(base)
                    dst = os.path.join(KB_IMAGES, base)
                    k = 1
                    while os.path.exists(dst) and os.path.normcase(os.path.abspath(dst)) != os.path.normcase(os.path.abspath(src)):
                        dst = os.path.join(KB_IMAGES, "%s_%d%s" % (stem, k, ext))
                        k += 1
                    if os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath(dst)):
                        shutil.copy2(src, dst)
                    rel = os.path.basename(dst)
                    if rel not in imgs:
                        imgs.append(rel)
                except Exception as e:
                    self.log("添加知识库图片失败：%s" % e)
            it["images"] = imgs
            kb_save(state["cat"], cur_items())
            set_images_lb()

        def del_images():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                return
            it = cur_items()[sel]
            imgs = list(it.get("images") or [])
            for idx in reversed(imgs_lb.curselection()):
                if 0 <= idx < len(imgs):
                    imgs.pop(idx)
            it["images"] = imgs
            kb_save(state["cat"], cur_items())
            set_images_lb()

        def use_images_as_refs():
            sel = state["sel"]
            if sel is None or sel >= len(cur_items()):
                return
            imgs = cur_items()[sel].get("images") or []
            paths = []
            for rel in imgs:
                p = rel if os.path.isabs(str(rel)) else os.path.join(KB_IMAGES, str(rel))
                if os.path.exists(p):
                    paths.append(p)
            if not paths:
                messagebox.showinfo("知识库", "该条目没有可用配图。", parent=win)
                return
            existing = list(getattr(self, "ref_imgs", []) or [])
            for p in paths:
                if p not in existing:
                    existing.append(p)
            self.set_refs(existing)
            self.log("知识库参考图已添加：%s" % "、".join(os.path.basename(p) for p in paths))

        def on_select(_evt=None):
            cur = lb.curselection()
            state["sel"] = cur[0] if cur else None
            load_selected()

        cat_cb.bind("<<ComboboxSelected>>", lambda e: load_cat())
        lb.bind("<<ListboxSelect>>", on_select)
        lb.bind("<Double-Button-1>", lambda e: insert_prompt())
        b_save.configure(command=save_current)
        b_del.configure(command=del_item)
        b_use.configure(command=insert_prompt)
        b_addimg.configure(command=add_images)
        b_delimg.configure(command=del_images)
        b_refimg.configure(command=use_images_as_refs)
        b_new.configure(command=new_item)
        load_cat()
        win.protocol("WM_DELETE_WINDOW", lambda: (setattr(self, "_kb_win", None), win.destroy()))
        self.log("知识库：%d 条动作、%d 条神态、%d 条舞蹈、%d 条运镜、%d 条方向、%d 条人体结构、%d 条审美、%d 条风格（审美库自动加载）" %
                 (len(kb_load("actions")), len(kb_load("expressions")), len(kb_load("dances")),
                  len(kb_load("camera")), len(kb_load("directions")), len(kb_load("anatomy")),
                  len(kb_load("aesthetics")), len(kb_load("styles"))))

    def open_library(self):
        win = getattr(self, "_lib_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    return
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        self._lib_win = win
        win.title("素材库 · 角色包 / 提示词 / 参考图")
        win.configure(bg=BG)
        win.geometry("%dx%d" % (int(880 * self.ds), int(600 * self.ds)))
        win.minsize(int(680 * self.ds), int(420 * self.ds))
        win.transient(self.root)
        self._lib_items = []
        os.makedirs(LIB_DIR, exist_ok=True)

        # 顶行：角色包
        prow = tk.Frame(win, bg=BG)
        prow.pack(fill="x", padx=int(12 * self.ds), pady=(int(10 * self.ds), int(4 * self.ds)))
        tk.Label(prow, text="角色包", font=self._font("small"), bg=BG, fg=MUTED).pack(side="left")
        pkg_var = tk.StringVar(value="默认库")
        pkg_cb = ttk.Combobox(prow, textvariable=pkg_var, values=self._lib_packages(), width=22,
                              state="readonly", style="Dark.TCombobox", font=self._font("combo"))
        pkg_cb.pack(side="left", padx=(int(6 * self.ds), int(10 * self.ds)))
        b_new = self._btn(prow, "新建角色包…", None)
        b_new.pack(side="left", padx=(0, int(6 * self.ds)))
        b_imp = self._btn(prow, "导入包文件夹…", None)
        b_imp.pack(side="left", padx=(0, int(6 * self.ds)))
        b_refresh = self._btn(prow, "刷新", None)
        b_refresh.pack(side="left", padx=(0, int(6 * self.ds)))
        b_open = self._btn(prow, "打开当前包文件夹", None)
        b_open.pack(side="left")
        b_apply_char = self._btn(prow, "套用此角色预设", None)
        b_apply_char.pack(side="left", padx=(int(6 * self.ds), 0))

        # 第二行：条目操作
        top = tk.Frame(win, bg=BG)
        top.pack(fill="x", padx=int(12 * self.ds), pady=(int(4 * self.ds), int(6 * self.ds)))
        b_add = self._btn(top, "添加当前提示词", None)
        b_add.pack(side="left", padx=(0, int(6 * self.ds)))
        b_img = self._btn(top, "导入图片…", None)
        b_img.pack(side="left", padx=(0, int(6 * self.ds)))
        b_voice_imp = self._btn(top, "导入声音…", None)
        b_voice_imp.pack(side="left", padx=(0, int(6 * self.ds)))
        b_url = self._btn(top, "从链接导入…", None)
        b_url.pack(side="left", padx=(0, int(6 * self.ds)))
        b_del = self._btn(top, "删除选中", None)
        b_del.pack(side="left", padx=(0, int(6 * self.ds)))

        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=int(12 * self.ds), pady=(0, int(8 * self.ds)))
        lwrap = tk.Frame(body, bg=FIELD, highlightbackground=BORDER, highlightthickness=1)
        lwrap.pack(side="left", fill="both", expand=True)
        lb = tk.Listbox(lwrap, bg=FIELD, fg=TEXT, selectbackground=ACCENT, selectforeground="#06101f",
                        font=self._font("body"), relief="flat", highlightthickness=0,
                        activestyle="none", selectmode="extended")
        sb = tk.Scrollbar(lwrap, command=lb.yview, troughcolor="#140f18", bg=CARD2,
                          activebackground=ACCENT, width=12)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)

        side = tk.Frame(body, bg=BG)
        side.pack(side="left", fill="y", padx=(int(10 * self.ds), 0))
        b_use_prompt = self._btn(side, "填入提示词", None)
        b_use_prompt.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_use_first = self._btn(side, "设为首帧图", None)
        b_use_first.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_use_last = self._btn(side, "设为尾帧图", None)
        b_use_last.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_use_ref = self._btn(side, "设为参考图", None)
        b_use_ref.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_use_voice = self._btn(side, "设为角色音色", None)
        b_use_voice.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_play_voice = self._btn(side, "试听声音", None)
        b_play_voice.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_char_refs = self._btn(side, "设为角色参考图", None)
        b_char_refs.pack(fill="x", pady=(0, int(6 * self.ds)))
        b_save_char = self._btn(side, "保存主界面为角色预设", None)
        b_save_char.pack(fill="x", pady=(0, int(6 * self.ds)))

        hint = tk.Label(win, text="", font=self._font("small"), bg=BG, fg=MUTED, anchor="w")
        hint.pack(fill="x", padx=int(12 * self.ds), pady=(0, int(8 * self.ds)))

        def curpkg():
            return pkg_var.get()

        def selected_all():
            out = []
            for idx in lb.curselection():
                if idx < len(self._lib_items):
                    out.append(self._lib_items[idx])
            return out

        def selected():
            it = selected_all()
            return it[0] if it else None

        def refresh():
            lb.delete(0, "end")
            self._lib_items = []
            pkg = curpkg()
            pv = self._lib_pkg_voice(pkg)
            if pv:
                self.set_voice(pv)
            hint.configure(text="当前包目录：" + self._lib_pkg_dir(pkg) +
                                ("    角色音色：" + os.path.basename(pv) if pv else "    角色音色：未设置") +
                                "    双击提示词填入；双击图片设首帧/声音设音色")
            for p in self._lib_load(pkg):
                name = p.get("name") or p["text"][:24]
                lb.insert("end", "【提示词】" + name)
                self._lib_items.append(("prompt", p))
            for path in self._lib_images(pkg):
                lb.insert("end", "【图片】" + os.path.basename(path))
                self._lib_items.append(("image", path))
            for path in self._lib_voices(pkg):
                lb.insert("end", "【声音】" + os.path.basename(path))
                self._lib_items.append(("voice", path))

        def use_prompt():
            it = selected()
            if not it or it[0] != "prompt":
                messagebox.showinfo("提示", "请先选中一条【提示词】", parent=win)
                return
            self.prompt_box.delete("1.0", "end")
            self.prompt_box.insert("1.0", it[1]["text"])
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()
            win.lift()

        def use_first():
            it = selected()
            if not it or it[0] != "image":
                messagebox.showinfo("提示", "请先选中一张【图片】", parent=win)
                return
            self.first_frame_var.set(it[1])
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()
            win.lift()

        def use_last():
            it = selected()
            if not it or it[0] != "image":
                messagebox.showinfo("提示", "请先选中一张【图片】", parent=win)
                return
            self.last_frame_var.set(it[1])
            if self.mode_var.get().startswith("图片"):
                self.mode_var.set(MODES[0])
                self.on_mode_change()
            win.lift()

        def use_ref():
            sels = selected_all()
            imgs = [it[1] for it in sels if it[0] == "image"]
            if not imgs:
                messagebox.showinfo("提示", "请先选中一张或多张【图片】（可按住 Ctrl / Shift 多选）", parent=win)
                return
            self.set_refs(imgs)
            win.lift()

        def use_voice():
            it = selected()
            if not it or it[0] != "voice":
                messagebox.showinfo("提示", "请先选中一个【声音】文件", parent=win)
                return
            self.set_voice(it[1])
            self._lib_set_pkg_voice(curpkg(), it[1])
            cdata = self._char_load(curpkg())
            cdata["voice"] = os.path.basename(it[1])
            self._char_save(cdata, curpkg())
            refresh()
            self.log("角色音色已设为：" + os.path.basename(it[1]))

        def play_voice():
            it = selected()
            if not it or it[0] != "voice":
                messagebox.showinfo("提示", "请先选中一个【声音】文件", parent=win)
                return
            try:
                os.startfile(it[1])
            except Exception as e:
                messagebox.showerror("试听失败", str(e), parent=win)

        def import_voices():
            files = filedialog.askopenfilenames(
                parent=win, title="选择声音文件",
                filetypes=[("音频", "*.wav *.mp3 *.m4a *.ogg *.flac *.aac"), ("所有文件", "*.*")])
            for src in files:
                try:
                    self._lib_add_voice_file(src, curpkg())
                except Exception as e:
                    messagebox.showerror("导入失败", str(e), parent=win)
            refresh()

        def set_char_refs():
            sels = selected_all()
            imgs = [it[1] for it in sels if it[0] == "image"]
            if not imgs:
                messagebox.showinfo("提示", "请先选中一张或多张【图片】（可按住 Ctrl / Shift 多选）", parent=win)
                return
            cdata = self._char_load(curpkg())
            cdata["refs"] = [os.path.basename(p) for p in imgs]
            self._char_save(cdata, curpkg())
            self.refresh_characters()
            self.log("角色预设参考图已更新：" + "、".join(os.path.basename(p) for p in imgs))

        def save_char_preset():
            cdata = self._char_load(curpkg())
            cdata["refs"] = [os.path.basename(p) for p in self.ref_imgs]
            if self.voice_path:
                cdata["voice"] = os.path.basename(self.voice_path)
            cdata["first_frame"] = os.path.basename(self.first_frame_var.get().strip())
            cdata["last_frame"] = os.path.basename(self.last_frame_var.get().strip())
            cdata["size"] = self.size_var.get()
            cdata["duration"] = self.frames_var.get()
            cdata["audio"] = self.audio_var.get()
            cdata["mode"] = self.mode_var.get()
            hp = (self.hidden_prompt or "").strip()
            if hp:
                cdata["hidden_prompt"] = hp
            else:
                cdata.pop("hidden_prompt", None)
            cdata.pop("prompt", None)
            if self._char_save(cdata, curpkg()):
                self.refresh_characters()
                self.log("已保存角色预设（%s）：参考图 %d 张，音色 %s，隐性提示词 %d 字" %
                         (curpkg(), len(self.ref_imgs),
                          os.path.basename(self.voice_path) if self.voice_path else "未设",
                          len(hp)))
            else:
                messagebox.showerror("保存失败", "无法写入 character.json", parent=win)

        def apply_char_preset_lib():
            pkg = curpkg()
            if not self._char_load(pkg):
                messagebox.showinfo(
                    "提示",
                    "这个角色包还没有预设：先在列表里选中参考图点「设为角色参考图」、"
                    "选中声音点「设为角色音色」，再点「保存主界面为角色预设」。",
                    parent=win)
                return
            self.apply_character(pkg)
            win.lift()

        def add_current_prompt():
            text = self.prompt_box.get("1.0", "end").strip()
            if not text:
                messagebox.showwarning("提示词为空", "主界面没有可保存的提示词", parent=win)
                return
            name = simpledialog.askstring("保存提示词", "给这条提示词起个名字（可留空）", parent=win) or ""
            prompts = self._lib_load(curpkg())
            prompts.append({"name": name.strip() or text[:20], "text": text})
            self._lib_save(prompts, curpkg())
            refresh()
            self.log("已加入素材库提示词")

        def import_images():
            files = filedialog.askopenfilenames(
                parent=win, title="选择图片",
                filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"), ("所有文件", "*.*")])
            for src in files:
                try:
                    self._lib_add_image_file(src, curpkg())
                except Exception as e:
                    messagebox.showerror("导入失败", str(e), parent=win)
            refresh()

        def add_from_url():
            url = simpledialog.askstring("从链接导入", "输入图片或 JSON 提示词库的 URL：", parent=win)
            if not url:
                return
            url = url.strip()

            def work():
                try:
                    msg = self._lib_import_url(url, curpkg())
                    win.after(0, lambda: (refresh(), messagebox.showinfo("导入完成", msg, parent=win)))
                except Exception as e:
                    win.after(0, lambda: messagebox.showerror("导入失败", str(e), parent=win))

            threading.Thread(target=work, daemon=True).start()

        def delete_sel():
            sels = selected_all()
            if not sels:
                return
            if not messagebox.askyesno("删除", "从素材库删除选中的 %d 项？" % len(sels), parent=win):
                return
            prompts = self._lib_load(curpkg())
            for it in sels:
                if it[0] == "prompt":
                    prompts = [p for p in prompts if p != it[1]]
                else:
                    try:
                        os.remove(it[1])
                    except Exception as e:
                        messagebox.showerror("删除失败", str(e), parent=win)
            self._lib_save(prompts, curpkg())
            refresh()

        def new_package():
            name = simpledialog.askstring("新建角色包", "角色包名称（例如 thanos）：", parent=win)
            if not name:
                return
            nm = self._lib_new_package(name)
            if not nm:
                messagebox.showwarning("名称无效", "角色包名称无效", parent=win)
                return
            pkg_cb.configure(values=self._lib_packages())
            pkg_var.set(nm)
            refresh()

        def import_package():
            d = filedialog.askdirectory(parent=win, title="选择角色包文件夹（内含 prompts.json 和/或图片）")
            if not d:
                return
            nm = self._lib_copy_folder(d)
            if not nm:
                return
            pkg_cb.configure(values=self._lib_packages())
            pkg_var.set(nm)
            refresh()
            self.log("已导入角色包: " + nm)

        def on_dbl(event):
            it = selected()
            if not it:
                return
            if it[0] == "prompt":
                use_prompt()
            elif it[0] == "voice":
                use_voice()
            else:
                use_first()

        pkg_cb.bind("<<ComboboxSelected>>", lambda e: refresh())
        b_new.configure(command=new_package)
        b_imp.configure(command=import_package)
        b_refresh.configure(command=refresh)
        b_open.configure(command=lambda: os.startfile(self._lib_pkg_dir(curpkg())))
        b_add.configure(command=add_current_prompt)
        b_img.configure(command=import_images)
        b_voice_imp.configure(command=import_voices)
        b_url.configure(command=add_from_url)
        b_del.configure(command=delete_sel)
        b_use_prompt.configure(command=use_prompt)
        b_use_first.configure(command=use_first)
        b_use_last.configure(command=use_last)
        b_use_ref.configure(command=use_ref)
        b_use_voice.configure(command=use_voice)
        b_play_voice.configure(command=play_voice)
        b_char_refs.configure(command=set_char_refs)
        b_save_char.configure(command=save_char_preset)
        b_apply_char.configure(command=apply_char_preset_lib)
        lb.bind("<Double-Button-1>", on_dbl)
        refresh()

    # ---------- 渲染 ----------
    def _build_render_cmd(self, frames_val, first_p, last_p, out_p, pf, size,
                          audio_arg, seed, is_image, audio, voices, prof,
                          extend_path=None, extend_frames=0):
        cmd = [
            TELA, "render", "--preset", PRESET,
            "--quant", "dit=int8", "--quant", "text=int8", "--quant", "vae-video-dec=int8",
            "--size", size, "--frames", str(frames_val), "--audio", audio_arg, "--seed", seed,
        ]
        if getattr(self, "lora_path_var", None) is not None:
            lora_p = self.lora_path_var.get().strip()
            if lora_p:
                try:
                    lora_s = float((getattr(self, "lora_strength_var", None).get() if getattr(self, "lora_strength_var", None) is not None else "1.0") or "1.0")
                except Exception:
                    lora_s = 1.0
                lora_mode = ((self.lora_mode_var.get() if getattr(self, "lora_mode_var", None) is not None else "fold") or "fold").strip()
                if lora_mode not in ("fold", "branch", "ref"):
                    lora_mode = "fold"
                cmd += ["--lora", "%s:%g:%s" % (lora_p, lora_s, lora_mode)]
        if prof["budget"] != "auto":
            cmd += ["--vram-budget", prof["budget"]]
        if prof["low"]:
            cmd += ["--preload-codecs", "off", "--qkv-chunk", "auto",
                    "--refiner-residency", "host", "--ram-budget", os.environ.get("TELA_RAM_BUDGET", "7gb")]
        if not is_image:
            if extend_path:
                cmd += ["--extend", "%s:%d" % (extend_path, int(extend_frames))]
            else:
                if first_p:
                    cmd += ["--first-frame", first_p]
                if last_p:
                    cmd += ["--last-frame", last_p]
        for p in self.ref_imgs:
            cmd += ["--ref", p]
        if not is_image:
            # tela 的 --ref 音频会与 --audio 唱词音轨冲突（实测会忽略 guide 改为自生成 32kHz 声音）
            if audio != AUDIO_SING:
                for v in voices:
                    cmd += ["--ref", v]
            try:
                nf = int(frames_val)
            except Exception:
                nf = 0
            if nf > 0:
                win = int(prof.get("win", 124))
                win_min = int(prof.get("win_min", 192))
                use_win = (nf >= win_min) if not prof["low"] else (nf > win)
                if nf > 651:
                    use_win = True
                    if not prof["low"]:
                        win = min(win, 124)
                if use_win and nf > win:
                    cmd += ["--window-frames", str(win), "--window-overlap", "22",
                            "--window-blend", "warmup:4:5"]
        cmd += ["--prompt", "@" + pf, "-o", out_p]
        return cmd

    def start_render(self):
        if self.render_proc is not None or getattr(self, "_long_running", False):
            return
        self._auto_clean_tela_cache()
        if not os.path.exists(TELA):
            messagebox.showerror("缺少 tela", "未找到 %s" % TELA)
            return
        miss = self._missing_models()
        if miss:
            messagebox.showwarning("模型不完整", "缺少：" + ",".join(miss))
            return
        prompt = self.prompt_box.get("1.0", "end").strip()
        if not prompt:
            messagebox.showwarning("提示词为空", "请先在提示词框填写你的场景描述")
            return
        # 主体点名册：先看整段提示词（包括所有 || 分段），再合成每段。
        subject_lock_on = bool(getattr(self, "subject_lock_var", None) is not None
                               and self.subject_lock_var.get())
        scene_auto_on = bool(getattr(self, "scene_auto_var", None) is not None
                             and self.scene_auto_var.get())
        self._roster_info = self._build_subject_roster(prompt) if subject_lock_on else None
        if self._roster_info:
            try:
                bits = ["%s×%d→%s" % (g["display"], g["count"], "/".join(g["tokens"]))
                        for g in self._roster_info["groups"]]
                self.log("主体点名册：" + "；".join(bits))
            except Exception:
                pass
        full_prompt = self.compose_prompt()
        seed = self.seed_var.get().strip()
        try:
            int(seed)
        except ValueError:
            messagebox.showwarning("种子", "种子必须是整数（-1 表示随机）")
            return
        # LoRA：留空则沿用预设自带加速 LoRA；填写后通过 --lora 追加/覆盖
        if getattr(self, "lora_path_var", None) is not None:
            lora_p = self.lora_path_var.get().strip()
            if lora_p:
                if not os.path.exists(lora_p):
                    alt_p = os.path.join(MODELS, "loras", lora_p)
                    if os.path.exists(alt_p):
                        lora_p = alt_p
                        self.lora_path_var.set(lora_p)
                    else:
                        messagebox.showerror(
                            "LoRA 文件不存在",
                            "找不到 LoRA 文件：\n%s\n\n请重新选择 .safetensors 文件。" % lora_p)
                        return
                try:
                    lora_s = float((self.lora_strength_var.get() or "1.0").strip())
                    if not math.isfinite(lora_s) or abs(lora_s) > 4.0:
                        raise ValueError
                except Exception:
                    messagebox.showwarning("LoRA 强度", "LoRA 强度必须是 -4.0 到 4.0 之间的数字（常用 0.5~1.0）")
                    return
                lora_mode = (self.lora_mode_var.get() or "fold").strip()
                if lora_mode not in ("fold", "branch", "ref"):
                    messagebox.showwarning("LoRA 模式", "LoRA 加载模式必须是 fold、branch 或 ref")
                    return
                self.log("LoRA：%s  强度=%g  模式=%s" % (os.path.basename(lora_p), lora_s, lora_mode))
        size = self.size_var.get()
        is_image = self.mode_var.get().startswith("图片")
        if is_image:
            frames, audio, ext = "1", "none", "png"
        else:
            frames, audio, ext = self._frames_from_ui(), self.audio_var.get(), "mp4"
            try:
                _sw, _sh = [int(x) for x in size.lower().split("x", 1)]
                if _sw * _sh > 1600000:
                    if not messagebox.askyesno(
                            "高分辨率视频",
                            "当前视频尺寸 %s 超过约 1.6MP。\n"
                            "在 8GB 显存下高分辨率视频通常会非常慢，甚至可能出现显存/内存不足。\n\n"
                            "建议：高分辨率（2K）仅用于「图片 (.png)」模式；视频可回到 736x416~1024x576。\n\n"
                            "仍要继续生成视频吗？" % size, parent=self.root):
                        return
            except Exception:
                pass
        first_frame = self.first_frame_var.get().strip()
        last_frame = self.last_frame_var.get().strip()
        voices = self._active_voices()
        voice = voices[0] if voices else ""
        audio_arg = audio
        sing_dur = None
        if not is_image and audio != AUDIO_SING:
            g = (self.sing_guide_path or "").strip()
            if g and os.path.exists(g):
                if messagebox.askyesno(
                        "使用唱词音轨",
                        "检测到已生成的唱词音轨：\n%s\n\n当前音频选项是「%s」（模型自己生成声音）。\n改用唱词音轨吗？" % (g, audio),
                        parent=self.root):
                    self.audio_var.set(AUDIO_SING)
                    audio = AUDIO_SING
                    try:
                        with wave.open(g, "rb") as w:
                            dur = w.getnframes() / float(w.getframerate() or 44100)
                        need = int(math.ceil(dur * 24.0 - 1e-6))
                        pick = None
                        for label, fs in sorted(DURATIONS, key=lambda x: int(x[1])):
                            if int(fs) >= need:
                                pick = (label, int(fs))
                                break
                        if pick is None:
                            k = int(math.ceil((need - 5) / 17.0))
                            self.frames_var.set(str(17 * k + 5))
                        else:
                            self.frames_var.set(pick[0])
                        frames = self._frames_from_ui()
                    except Exception:
                        pass
                    self.log("已改用唱词音轨：%s" % g)
        if not is_image and audio == AUDIO_SING:
            audio_arg = (self.sing_guide_path or "").strip()
            if not audio_arg or not os.path.exists(audio_arg):
                messagebox.showwarning("唱词音轨", "还没有可用的唱词音轨：请先点「唱词音高…」生成并套用")
                return
            try:
                with wave.open(audio_arg, "rb") as w:
                    sing_dur = w.getnframes() / float(w.getframerate() or 44100)
            except Exception:
                sing_dur = None
            full_prompt = self._ensure_sing_prompt(full_prompt)
            self.log("已追加演唱/对口型指令")
        if (not is_image and audio != AUDIO_SING
                and getattr(self, "no_speech_lock_var", None) is not None
                and self.no_speech_lock_var.get()):
            has_dialogue = bool(re.search(r"<d\b[^>]*>.*?</d>", full_prompt, flags=re.I | re.S))
            if has_dialogue:
                self.log("闭口锁：检测到 <d>…</d> 台词标记，允许角色说话")
            else:
                full_prompt = self._apply_silence_lock(full_prompt)
                self.log("闭口锁：未检测到 <d> 台词标记，已追加闭口/静音约束")
        if getattr(self, "_roster_info", None):
            try:
                active_full = list(self._roster_mentioned(self._roster_info, prompt))
                for g in self._roster_info["groups"]:
                    if not g.get("mentioned"):
                        for t in g.get("tokens", []):
                            if t not in active_full:
                                active_full.append(t)
                lock = self._roster_lock_clause(self._roster_info, active_full, [])
                if lock:
                    p2, ok = self._append_to_prompt_section(full_prompt, "detailed_description", lock)
                    full_prompt = p2 if ok else (full_prompt.rstrip() + "\n" + lock)
            except Exception:
                pass
        long_on = (not is_image and getattr(self, "long_video_var", None) is not None
                   and self.long_video_var.get())
        if not is_image and scene_auto_on and not long_on:
            try:
                sc = self._scene_direction_clause(prompt, 1, 1, "", False, None)
                if sc:
                    p2, ok = self._append_to_prompt_section(full_prompt, "detailed_description", sc)
                    full_prompt = p2 if ok else (full_prompt.rstrip() + "\n" + sc)
                    self.log("场景方向自动推理：已写入场景记忆 / 屏幕方向 / 180°轴线 / 运镜意图约束")
            except Exception as e:
                self.log("场景方向自动推理失败（已忽略）：%s" % e)
        if not is_image:
            for label, p in (("首帧图", first_frame), ("尾帧图", last_frame),
                             ("唱词音轨", audio_arg if audio == AUDIO_SING else "")):
                if p and not os.path.exists(p):
                    messagebox.showwarning(label, "找不到文件：" + p)
                    return
            for i, v in enumerate(voices, 1):
                if v and not os.path.exists(v):
                    messagebox.showwarning("角色音色 %d" % i, "找不到文件：" + v)
                    return
        for p in self.ref_imgs:
            if not os.path.exists(p):
                messagebox.showwarning("参考图", "找不到文件：" + p)
                return
        outdir = self.outdir_var.get().strip() or DEFAULT_OUT
        try:
            os.makedirs(outdir, exist_ok=True)
        except Exception as e:
            messagebox.showerror("输出目录", str(e))
            return
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        outfile = os.path.join(outdir, "h3_%s.%s" % (ts, ext))
        pf = os.path.join(tempfile.gettempdir(), "tela_prompt_%s.txt" % ts)
        with open(pf, "w", encoding="utf-8") as f:
            f.write(full_prompt)
        if self.hidden_prompt.strip():
            self.log("已拼接隐性提示词（%d 字），最终提示词 %d 字" %
                     (len(self.hidden_prompt.strip()), len(full_prompt)))

        prof = VRAM_BY_LABEL.get(self.vram_var.get().strip(), VRAM_BY_LABEL[VRAM_PROFILES[0][0]])
        if prof["low"]:
            self.log("显存策略：%s（预算 %s，关闭预载，refiner 驻主机内存，RAM 预算 7GB）" %
                     (self.vram_var.get(), prof["budget"].upper()))
        elif prof["budget"] != "auto":
            self.log("显存策略：%s" % self.vram_var.get())
        if not is_image and audio != AUDIO_SING:
            if len(voices) > 1:
                self.log("多角色音色参考已附加：%d 个（对应 <Audio 1..%d>）" % (len(voices), len(voices)))
        elif not is_image and audio == AUDIO_SING and voices:
            self.log("已启用唱词音轨，跳过角色音色参考（避免 tela 忽略 guide）")

        # —— 长视频分段：每段尾帧自动作为下一段首帧，最后自动拼接 ——
        long_on = (not is_image and getattr(self, "long_video_var", None) is not None
                   and self.long_video_var.get())
        seg_frames = FRAME_BY_LABEL.get(self.seg_len_var.get().strip(), 124) if long_on else 124
        try:
            total_frames = int(frames)
        except Exception:
            total_frames = 0
        seg_plan = []
        if long_on and total_frames > int(seg_frames):
            ff = self.find_ffmpeg_exe()
            if not ff:
                messagebox.showwarning("长视频分段", "未找到 ffmpeg，无法抽取尾帧/拼接。请先安装 ffmpeg 或设置 TELA_FFMPEG。")
                return
            seg_plan = plan_long_segments(total_frames, int(seg_frames))
            if len(seg_plan) < 2:
                seg_plan = []
        if long_on and total_frames and not seg_plan:
            self.log("长视频分段：所选总时长不超过每段（%.1f 秒），按单段生成" % (int(seg_frames) / 24.0))
        if seg_plan:
            workdir = os.path.join(outdir, "_long_%s" % ts)
            try:
                os.makedirs(workdir, exist_ok=True)
            except Exception as e:
                messagebox.showerror("长视频分段", str(e))
                return
            self.log("长视频分段：%d 段，帧数 %s（合计 %d 帧 ≈ %.1f 秒），每段上限 %d 帧" %
                     (len(seg_plan), ",".join(str(x) for x in seg_plan), sum(seg_plan),
                      sum(seg_plan) / 24.0, int(seg_frames)))
            if audio == AUDIO_SING and sing_dur is not None and sum(seg_plan) / 24.0 > sing_dur + 0.05:
                self.log("注意：唱词音轨只有 %.2f 秒，长于该时长的片段将改用静音（audio=none）" % sing_dur)
            nseg = len(seg_plan)
            smart_long = bool(getattr(self, "smart_long_var", None) is not None
                              and self.smart_long_var.get())
            native_long = bool(getattr(self, "native_extend_var", None) is not None
                               and self.native_extend_var.get())
            if native_long and audio != "none":
                self.log("原生续写（--extend）仅在音频=无时可用；当前音频=%s，本片改用尾帧接龙" % audio)
                native_long = False
            if native_long:
                self.log("长视频续接：原生 --extend（每段从上一段真实尾帧续写，动作与朝向更连贯）")
            else:
                self.log("长视频续接：尾帧接龙（每段以上一段尾帧作首帧）")
            if smart_long:
                beats = self._split_long_prompt(prompt)
                if len(beats) > 1:
                    self.log("智能续写：提示词按 || 分为 %d 段（将分配到 %d 个片段）" %
                             (len(beats), nseg))
                else:
                    self.log("智能续写：每段自动补充续写约束，并尝试用本地视觉模型识别上一段尾帧")
                seg_prompts = []
                seg_raws = []
                cut_flags = [False] * nseg
                roster = getattr(self, "_roster_info", None)
                prev_active = set()
                seg_lock_logs = []
                always_tokens = []
                if roster:
                    for g in roster.get("groups", []):
                        if not g.get("mentioned"):
                            for t in g.get("tokens", []):
                                if t not in always_tokens:
                                    always_tokens.append(t)
                for i in range(nseg):
                    if len(beats) <= 1:
                        beat = beats[0]
                    elif len(beats) >= nseg:
                        beat = beats[i] if i < nseg - 1 else " ".join(beats[nseg - 1:])
                    else:
                        beat = beats[min(i, len(beats) - 1)]
                    beat, cut_i = self._strip_cut_marker(beat)
                    seg_raws.append(beat)
                    if cut_i and i > 0:
                        cut_flags[i] = True
                        self.log("分段 %d：检测到新镜头标记 → 从新机位/新分镜独立生成（不接上一段尾帧，不做原生续写）" % (i + 1))
                    p_i = self.compose_prompt(beat)
                    if audio == AUDIO_SING:
                        p_i = self._ensure_sing_prompt(p_i)
                    elif (getattr(self, "no_speech_lock_var", None) is not None
                          and self.no_speech_lock_var.get()):
                        if not re.search(r"<d\b[^>]*>.*?</d>", p_i, flags=re.I | re.S):
                            p_i = self._apply_silence_lock(p_i)
                    if roster:
                        mentioned = self._roster_mentioned(roster, beat)
                        active = list(dict.fromkeys(list(mentioned) + list(always_tokens)))
                        for t in prev_active:
                            if t not in active:
                                active.append(t)
                        carried = [t for t in active if t in prev_active]
                        lock = self._roster_lock_clause(roster, active, carried)
                        if lock:
                            p2, ok = self._append_to_prompt_section(p_i, "detailed_description", lock)
                            p_i = p2 if ok else (p_i.rstrip() + "\n" + lock)
                        prev_active = set(active)
                        seg_lock_logs.append("段%d:%s" % (i + 1, ",".join(active)))
                    seg_prompts.append(p_i)
                if roster:
                    self.log("主体点名册逐段锁定：" + " | ".join(seg_lock_logs))
            else:
                seg_prompts = [full_prompt] * nseg
                seg_raws = [prompt] * nseg
                cut_flags = [False] * nseg
            if scene_auto_on:
                self.log("场景方向自动推理：已启用（场景记忆 + 屏幕方向 + 180°轴线 + 运镜意图）")
            hold_frames = 0
            try:
                hv = self.hold_frames_var.get().strip()
                hold_frames = 0 if hv in ("关", "") else int(hv.split()[0])
            except Exception:
                hold_frames = 0
            if hold_frames > 0:
                self.log("首帧冻结：续接段开头先保留上一段尾帧 %d 帧（约 %.2f 秒），之后再按提示词开始变化" %
                         (hold_frames, hold_frames / 24.0))
            self.status_var.set("分段渲染中…")
            self.btn_gen.configure(state="disabled")
            self.btn_stop.configure(state="normal")
            self._render_outfile = outfile
            self._long_cancel = False
            self._long_running = True
            threading.Thread(target=self._run_long_split, args=(
                seg_plan, first_frame, last_frame, outfile, size, audio_arg, seed,
                is_image, audio, voices, prof, workdir, ff, sing_dur,
                seg_prompts, smart_long, native_long, cut_flags, hold_frames,
                scene_auto_on, prompt, seg_raws), daemon=True).start()
            return

        cmd = self._build_render_cmd(frames, first_frame, last_frame, outfile, pf, size,
                                     audio_arg, seed, is_image, audio, voices, prof)
        if "--window-frames" in cmd:
            wi = cmd.index("--window-frames")
            oi = cmd.index("--window-overlap")
            try:
                nf = int(frames)
            except Exception:
                nf = 0
            self.log("分窗生成：每窗 %s 帧 / 重叠 %s 帧 / warmup:4:5（共 %d 帧 ≈ %.1f 秒）" %
                     (cmd[wi + 1], cmd[oi + 1], nf, nf / 24.0))
        self.log("$ " + " ".join(cmd))
        self.status_var.set("渲染中…")
        self.btn_gen.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self._render_outfile = outfile
        try:
            self.render_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:
            self.render_proc = None
            self.btn_gen.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.status_var.set("启动失败")
            messagebox.showerror("启动失败", str(e))
            return
        threading.Thread(target=self._pump_render, daemon=True).start()

    def _pump_render(self):
        proc = self.render_proc
        try:
            stream = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline=None)
            for line in stream:
                self._ui_log(line.rstrip())
        except Exception as e:
            self._ui_log("[读取输出失败] %s" % e)
        rc = proc.wait()
        out = self._render_outfile
        self.root.after(0, lambda: self._render_done(rc, out))

    def _smooth_concat_long(self, ff, seg_paths, seg_plan, outfile):
        """平滑拼接：第 2 段起去掉与上一段尾帧重复的首帧（及对应音频）后统一重编码合并。"""
        n = len(seg_paths)
        ffprobe = os.path.join(os.path.dirname(ff), "ffprobe.exe")
        has_a = []
        sr, ch = 48000, 2
        for p in seg_paths:
            info = ""
            try:
                cp = subprocess.run(
                    [ffprobe, "-v", "error", "-select_streams", "a:0",
                     "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0", p],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW)
                info = cp.stdout.decode("utf-8", "ignore").strip()
            except Exception:
                info = ""
            if info:
                has_a.append(True)
                parts = info.split(",")
                try:
                    if parts[0].strip().isdigit():
                        sr = int(parts[0].strip())
                    if len(parts) > 1 and parts[1].strip().isdigit():
                        ch = int(parts[1].strip())
                except Exception:
                    pass
            else:
                has_a.append(False)
        layout = "stereo" if ch >= 2 else "mono"
        inputs = []
        for p in seg_paths:
            inputs += ["-i", p]
        parts = []
        if not any(has_a):
            for i in range(n):
                if i == 0:
                    parts.append("[0:v]setpts=PTS-STARTPTS[v0];")
                else:
                    parts.append("[%d:v]trim=start_frame=1,setpts=PTS-STARTPTS[v%d];" % (i, i))
            parts.append("".join("[v%d]" % i for i in range(n)) +
                         "concat=n=%d:v=1:a=0[vout]" % n)
            cmd = [ff, "-y", "-v", "error"] + inputs + [
                "-filter_complex", "".join(parts), "-map", "[vout]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", outfile]
            return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                  creationflags=CREATE_NO_WINDOW)
        for i in range(n):
            if i == 0:
                parts.append("[0:v]setpts=PTS-STARTPTS[v0];")
                if has_a[i]:
                    parts.append("[0:a]asetpts=PTS-STARTPTS[a0];")
                else:
                    parts.append("anullsrc=r=%d:cl=%s,atrim=duration=%.6f,asetpts=PTS-STARTPTS[a0];" % (
                        sr, layout, seg_plan[i] / 24.0))
            else:
                parts.append("[%d:v]trim=start_frame=1,setpts=PTS-STARTPTS[v%d];" % (i, i))
                dur = max(0.001, (seg_plan[i] - 1) / 24.0)
                if has_a[i]:
                    parts.append("[%d:a]atrim=start=0.041666667,asetpts=PTS-STARTPTS[a%d];" % (i, i))
                else:
                    parts.append("anullsrc=r=%d:cl=%s,atrim=duration=%.6f,asetpts=PTS-STARTPTS[a%d];" % (
                        sr, layout, dur, i))
        parts.append("".join("[v%d][a%d]" % (i, i) for i in range(n)) +
                     "concat=n=%d:v=1:a=1[vout][aout]" % n)
        cmd = [ff, "-y", "-v", "error"] + inputs + [
            "-filter_complex", "".join(parts), "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", outfile]
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              creationflags=CREATE_NO_WINDOW)

    def _native_xfade_concat(self, ff, seg_paths, seg_plan, outfile, fade_frames=4):
        """把原生续写生成的分段用短叠化拼接，减少段间残余的跳切。"""
        n = len(seg_paths)
        if n <= 1:
            return subprocess.run(
                [ff, "-y", "-v", "error", "-i", seg_paths[0], "-c", "copy",
                 "-movflags", "+faststart", outfile],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
        fade = fade_frames / 24.0
        inputs = []
        filters = []
        for i, p in enumerate(seg_paths):
            inputs += ["-i", p]
            filters.append("[%d:v]fps=24,settb=AVTB,setpts=PTS-STARTPTS[v%d]" % (i, i))
        acc_label = "v0"
        acc_frames = seg_plan[0]
        for i in range(1, n):
            off = (acc_frames - fade_frames) / 24.0
            out_label = "vx%d" % i
            filters.append("[%s][v%d]xfade=transition=fade:duration=%.6f:offset=%.6f[%s]" %
                           (acc_label, i, fade, off, out_label))
            acc_label = out_label
            acc_frames = acc_frames + seg_plan[i] - fade_frames
        cmd = [ff, "-y", "-v", "error"] + inputs + [
            "-filter_complex", ";".join(filters), "-map", "[%s]" % acc_label,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-r", "24", "-an", "-movflags", "+faststart", outfile]
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              creationflags=CREATE_NO_WINDOW)

    def _apply_hold_frames(self, ff, seg_path, prev_png, hold_k, fr, out_path, native=False):
        """首帧冻结：续接段开头保留 K 帧上一段尾帧，然后才按提示词变化。
        保持该段总帧数 fr 不变（用冻结帧替换段尾 K 帧）。
        - 首帧接龙模式（平滑拼接会丢弃每段首帧）：[g0] + [prev]*K + g1..g(fr-1-K)
        - 原生续写模式（xfade 不丢首帧）：[prev]*K + g0..g(fr-1-K)
        段内音轨（若有）原样保留，时长不变。"""
        if hold_k <= 0 or fr <= 4:
            return None
        k = min(int(hold_k), fr - 4)
        if native:
            fg = ("[1:v]trim=end_frame=%d,setpts=PTS-STARTPTS[b];"
                  "[0:v]trim=start_frame=0:end_frame=%d,setpts=PTS-STARTPTS[c];"
                  "[b][c]concat=n=2:v=1:a=0[v]") % (k, fr - k)
        else:
            fg = ("[0:v]trim=start_frame=0:end_frame=1,setpts=PTS-STARTPTS[a];"
                  "[1:v]trim=end_frame=%d,setpts=PTS-STARTPTS[b];"
                  "[0:v]trim=start_frame=1:end_frame=%d,setpts=PTS-STARTPTS[c];"
                  "[a][b][c]concat=n=3:v=1:a=0[v]") % (k, fr - k)
        cmd = [ff, "-y", "-v", "error", "-i", seg_path,
               "-loop", "1", "-framerate", "24", "-i", prev_png,
               "-filter_complex", fg, "-map", "[v]", "-map", "0:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
               "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out_path]
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              creationflags=CREATE_NO_WINDOW)

    def _run_long_split(self, seg_plan, first_frame, last_frame, outfile, size,
                        audio_arg, seed, is_image, audio, voices, prof, workdir, ff, sing_dur,
                        seg_prompts, smart_long, native_long=False, cut_flags=None, hold_frames=0,
                        scene_auto_on=False, scene_source="", seg_raws=None):
        n = len(seg_plan)
        cut_flags = list(cut_flags or [])
        seg_raws = list(seg_raws or [])
        rc_final = 0
        seg_paths = []
        prev_first = first_frame or ""
        cum = 0
        prev_caption = ""
        scene_mem = None
        if scene_auto_on:
            _src = scene_source or (seg_raws[0] if seg_raws else (seg_prompts[0] if seg_prompts else ""))
            scene_mem = {"base": infer_scene_direction(_src)}
        try:
            for i, fr in enumerate(seg_plan):
                if getattr(self, "_long_cancel", False):
                    rc_final = 130
                    self._ui_log("已停止分段渲染")
                    break
                self.root.after(0, self.status_var.set, "分段渲染 %d/%d…" % (i + 1, n))
                seg_out = os.path.join(workdir, "seg_%02d.mp4" % (i + 1))
                seg_audio = audio_arg
                if audio == AUDIO_SING:
                    seg_start = cum / 24.0
                    seg_dur = fr / 24.0
                    seg_audio = os.path.join(workdir, "audio_%02d.wav" % (i + 1))
                    if sing_dur is not None and seg_start >= sing_dur - 0.05:
                        seg_audio = "none"
                    else:
                        args = [ff, "-y", "-v", "error", "-ss", "%.3f" % seg_start]
                        if sing_dur is not None:
                            args += ["-t", "%.3f" % max(0.02, min(seg_dur, sing_dur - seg_start))]
                        else:
                            args += ["-t", "%.3f" % seg_dur]
                        args += ["-i", audio_arg, "-vn", "-c:a", "pcm_s16le", seg_audio]
                        cp = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                            creationflags=CREATE_NO_WINDOW)
                        if cp.returncode != 0 or not os.path.exists(seg_audio) or os.path.getsize(seg_audio) == 0:
                            self._ui_log("  [警告] 第 %d 段音频切片失败，本段改用 audio=none" % (i + 1))
                            seg_audio = "none"
                seg_last = last_frame if i == n - 1 else ""
                cut_here = bool(i > 0 and i < len(cut_flags) and cut_flags[i])
                seg_first = "" if cut_here else prev_first
                base_prompt = seg_prompts[i] if i < len(seg_prompts) else seg_prompts[-1]
                if smart_long and i > 0 and not cut_here:
                    seg_prompt = self._add_continuation(base_prompt, i + 1, n, prev_caption)
                    if prev_caption:
                        self._ui_log("  续写提示已加入上一段尾帧描述（第 %d 段 → 第 %d 段）" % (i, i + 1))
                    else:
                        self._ui_log("  续写提示已补充（第 %d 段 → 第 %d 段）" % (i, i + 1))
                else:
                    seg_prompt = base_prompt
                if scene_auto_on:
                    raw_i = seg_raws[i] if i < len(seg_raws) else (
                        seg_raws[0] if seg_raws else base_prompt)
                    new_scene_i = _is_new_scene(raw_i)
                    if new_scene_i:
                        scene_mem = {"base": infer_scene_direction(raw_i)}
                        self._ui_log("  [场景方向推理] 第 %d 段显式换景：重置场景记忆为新场景" % (i + 1))
                    try:
                        sc = self._scene_direction_clause(
                            raw_i, i + 1, n, "" if new_scene_i else prev_caption, cut_here, scene_mem)
                        if sc:
                            p2, ok = self._append_to_prompt_section(
                                seg_prompt, "detailed_description", sc)
                            seg_prompt = p2 if ok else (seg_prompt.rstrip() + "\n" + sc)
                            try:
                                with open(os.path.join(workdir, "scene_mem_%02d.txt" % (i + 1)),
                                          "w", encoding="utf-8") as sf:
                                    sf.write(sc)
                            except Exception:
                                pass
                            self._ui_log("  [场景方向推理] 已追加场景记忆 / 屏幕方向 / 180°轴线 / 运镜意图约束")
                    except Exception as e:
                        self._ui_log("  [场景方向推理] 跳过（%s）" % e)
                if cut_here:
                    self._ui_log("  第 %d 段为新镜头位：按独立分镜生成（不接上一段尾帧；保留角色参考与主体锁定）" % (i + 1))
                seg_pf = os.path.join(workdir, "prompt_%02d.txt" % (i + 1))
                with open(seg_pf, "w", encoding="utf-8") as fp:
                    fp.write(seg_prompt)
                # 原生续写：用上一段末尾的少数真实帧作为 --extend 条件，保留动作惯性/朝向
                use_extend = bool(native_long and i > 0 and not cut_here)
                tail_clip = ""
                tail_n = 22
                seg_tmp = os.path.join(workdir, "seg_%02d_ext.mp4" % (i + 1))
                if use_extend:
                    prev_out = seg_paths[-1]
                    prev_fr = seg_plan[i - 1]
                    # tela 的 --extend 帧数必须落在 VAE 网格（1 或 5+17k）上；34 会被自动压到 22
                    # 导致裁剪时多裁 12 帧、跳过新生成的动作，因此直接用合法的 22 帧（约 0.92s）
                    tail_n = 22 if prev_fr >= 22 else (5 if prev_fr >= 5 else 0)
                    if tail_n <= 0:
                        use_extend = False
                if use_extend:
                    tail_clip = os.path.join(workdir, "tail_%02d.mp4" % i)
                    cp = subprocess.run(
                        [ff, "-y", "-v", "error", "-i", prev_out,
                         "-vf", "trim=start_frame=%d,setpts=PTS-STARTPTS" % (prev_fr - tail_n),
                         "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", tail_clip],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(tail_clip) or os.path.getsize(tail_clip) == 0:
                        self._ui_log("  [警告] 提取上一段尾部 %d 帧失败，改用尾帧接龙: %s" %
                                     (tail_n, cp.stderr.decode("utf-8", "ignore")[:200]))
                        use_extend = False
                if use_extend:
                    gen_fr = ((fr + 16) // 17) * 17
                    cmd = self._build_render_cmd(str(gen_fr + tail_n), "", "", seg_tmp, seg_pf, size,
                                                 seg_audio, seed, False, audio, voices, prof,
                                                 extend_path=tail_clip, extend_frames=tail_n)
                    src = "原生 --extend 续写（上一段末 %d 帧）" % tail_n
                else:
                    cmd = self._build_render_cmd(str(fr), seg_first, seg_last, seg_out, seg_pf, size,
                                                 seg_audio, seed, False, audio, voices, prof)
                    if cut_here:
                        src = "新镜头位（独立分镜生成）"
                    else:
                        src = "上一段尾帧" if i > 0 else ("所选首帧图" if first_frame else "文生视频")
                self._ui_log("长视频分段 [%d/%d]：%d 帧（%.2f 秒），%s" %
                             (i + 1, n, fr, fr / 24.0, src))
                if "--window-frames" in cmd:
                    wi = cmd.index("--window-frames")
                    oi = cmd.index("--window-overlap")
                    self._ui_log("  本段内部再分窗：每窗 %s 帧 / 重叠 %s 帧" % (cmd[wi + 1], cmd[oi + 1]))
                self._ui_log("$ " + " ".join(cmd))
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            creationflags=CREATE_NO_WINDOW)
                except Exception as e:
                    rc_final = 1
                    self._ui_log("启动失败: %s" % e)
                    break
                self.render_proc = proc
                try:
                    stream = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline=None)
                    for line in stream:
                        self._ui_log(line.rstrip())
                except Exception as e:
                    self._ui_log("[读取输出失败] %s" % e)
                rc = proc.wait()
                self.render_proc = None
                if getattr(self, "_long_cancel", False):
                    rc_final = 130
                    self._ui_log("已停止分段渲染")
                    break
                if use_extend and rc == 0 and os.path.exists(seg_tmp) and os.path.getsize(seg_tmp) > 0:
                    # tela 的 --extend 输出 = 重叠的尾部帧 + 新帧，这里裁掉重复的 tail_n 帧只保留新帧
                    cp = subprocess.run(
                        [ff, "-y", "-v", "error", "-i", seg_tmp,
                         "-vf", "trim=start_frame=%d:end_frame=%d,setpts=PTS-STARTPTS" % (tail_n, tail_n + fr),
                         "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                         "-pix_fmt", "yuv420p", "-movflags", "+faststart", seg_out],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(seg_out) or os.path.getsize(seg_out) == 0:
                        rc = 1
                        self._ui_log("  [回退] 裁剪原生续写结果失败，改用尾帧接龙重试本段: %s" %
                                     cp.stderr.decode("utf-8", "ignore")[:200])
                elif use_extend:
                    rc = 1
                    self._ui_log("  [回退] 原生续写失败，改用尾帧接龙重试本段")
                if use_extend and rc != 0:
                    use_extend = False
                    cmd = self._build_render_cmd(str(fr), seg_first, seg_last, seg_out, seg_pf, size,
                                                 seg_audio, seed, False, audio, voices, prof)
                    self._ui_log("$ " + " ".join(cmd))
                    try:
                        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                creationflags=CREATE_NO_WINDOW)
                        self.render_proc = proc
                        stream = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline=None)
                        for line in stream:
                            self._ui_log(line.rstrip())
                        rc = proc.wait()
                        self.render_proc = None
                    except Exception as e:
                        rc = 1
                        self._ui_log("  回退启动/读取失败: %s" % e)
                if getattr(self, "_long_cancel", False):
                    rc_final = 130
                    self._ui_log("已停止分段渲染")
                    break
                if rc != 0 or not os.path.exists(seg_out) or os.path.getsize(seg_out) == 0:
                    rc_final = rc if rc != 0 else 1
                    self._ui_log("✗ 第 %d/%d 段生成失败（exit %s）" % (i + 1, n, rc))
                    break
                if i > 0 and not cut_here and int(hold_frames or 0) > 0:
                    prev_last_png = os.path.join(workdir, "last_%02d.png" % i)
                    if os.path.exists(prev_last_png):
                        seg_hold = os.path.join(workdir, "seg_%02d_hold.mp4" % (i + 1))
                        cp_hold = self._apply_hold_frames(
                            ff, seg_out, prev_last_png, int(hold_frames), fr, seg_hold,
                            native=bool(use_extend))
                        if (cp_hold is not None and cp_hold.returncode == 0
                                and os.path.exists(seg_hold) and os.path.getsize(seg_hold) > 0):
                            seg_out = seg_hold
                            self._ui_log("  ✓ 首帧冻结：段首保留上一段尾帧 %d 帧（%.2f 秒），按提示词的变化延后开始（总时长不变）" %
                                         (int(hold_frames), int(hold_frames) / 24.0))
                        else:
                            errh = cp_hold.stderr.decode("utf-8", "ignore")[:200] if cp_hold is not None else "skip"
                            self._ui_log("  [警告] 首帧冻结处理失败，保留原段: " + errh)
                    else:
                        self._ui_log("  [警告] 未找到上一段尾帧，跳过首帧冻结")
                seg_paths.append(seg_out)
                cum += fr
                if i < n - 1:
                    last_png = os.path.join(workdir, "last_%02d.png" % (i + 1))
                    cp = subprocess.run(
                        [ff, "-y", "-v", "error", "-i", seg_out,
                         "-vf", "select=eq(n\\,%d)" % (fr - 1),
                         "-fps_mode", "passthrough", "-frames:v", "1", last_png],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(last_png) or os.path.getsize(last_png) == 0:
                        rc_final = 1
                        self._ui_log("✗ 提取第 %d 段尾帧失败：%s" %
                                     (i + 1, cp.stderr.decode("utf-8", "ignore")[:300]))
                        break
                    prev_first = last_png
                    if smart_long:
                        self._ui_log("  正在识别第 %d 段尾帧（本地视觉模型）…" % (i + 1))
                        cap = self._vlm_describe_frame(last_png)
                        if cap:
                            prev_caption = cap
                            try:
                                with open(os.path.join(workdir, "caption_%02d.txt" % (i + 1)),
                                          "w", encoding="utf-8") as cf:
                                    cf.write(cap)
                            except Exception:
                                pass
                            self._ui_log("  [尾帧识别] " + cap)
                        else:
                            prev_caption = ""
                            self._ui_log("  [尾帧识别] 本地视觉模型未就绪，下一段使用纯文本续写约束")
                    else:
                        prev_caption = ""
                    self._ui_log("  ✓ 第 %d 段完成，尾帧已作为下一段首帧" % (i + 1))
                else:
                    self._ui_log("  ✓ 第 %d/%d 段完成" % (i + 1, n))
            if rc_final == 0 and len(seg_paths) == n:
                listfile = os.path.join(workdir, "concat.txt")
                with open(listfile, "w", encoding="utf-8") as fp:
                    for p in seg_paths:
                        fp.write("file '%s'\n" % p.replace("\\", "/").replace("'", "'\\''"))
                if native_long:
                    self._ui_log("正在平滑拼接 %d 段为完整视频（原生续写 + 4 帧叠化）…" % n)
                    cp = self._native_xfade_concat(ff, seg_paths, seg_plan, outfile, fade_frames=4)
                    if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                        err_msg = cp.stderr.decode("utf-8", "ignore")[:200]
                        self._ui_log("  [重试] 叠化拼接失败：%s；改用直接拷贝拼接…" % err_msg)
                        cp = subprocess.run(
                            [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listfile,
                             "-c", "copy", "-movflags", "+faststart", outfile],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                        self._ui_log("  [重试] 直接拷贝拼接失败，改用重编码拼接…")
                        cp = subprocess.run(
                            [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listfile,
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                             "-movflags", "+faststart", outfile],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                        rc_final = 1
                        self._ui_log("✗ 拼接失败：%s" % cp.stderr.decode("utf-8", "ignore")[:300])
                    else:
                        self._ui_log("✓ 长视频原生续写拼接完成：%d 段 → %s" % (n, outfile))
                else:
                    self._ui_log("正在平滑拼接 %d 段为完整视频（去掉后续片段重复的首帧）…" % n)
                    cp = self._smooth_concat_long(ff, seg_paths, seg_plan, outfile)
                    if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                        self._ui_log("  [重试] 平滑拼接失败：%s" % cp.stderr.decode("utf-8", "ignore")[:200])
                        cp = subprocess.run(
                            [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listfile,
                             "-c", "copy", "-movflags", "+faststart", outfile],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
                        if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                            self._ui_log("  [重试] 直接拷贝拼接失败，改用重编码拼接…")
                            cp = subprocess.run(
                                [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listfile,
                                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                                 "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", outfile],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
                    if cp.returncode != 0 or not os.path.exists(outfile) or os.path.getsize(outfile) == 0:
                        rc_final = 1
                        self._ui_log("✗ 拼接失败：%s" % cp.stderr.decode("utf-8", "ignore")[:300])
                    else:
                        self._ui_log("✓ 长视频平滑拼接完成：%d 段 → %s" % (n, outfile))
        finally:
            self.render_proc = None
            self._long_running = False
            self.root.after(0, lambda: self._render_done(rc_final, outfile if rc_final == 0 else None))

    def _maybe_start_upscale(self, out):
        if not getattr(self, "upscale_2x_var", None) or not self.upscale_2x_var.get():
            return False
        low = str(out).lower()
        is_img = low.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp"))
        is_vid = low.endswith((".mp4", ".mov", ".mkv", ".webm"))
        if not is_img and not is_vid:
            return False
        if not self.find_upscaler_exe():
            self.log("2x超分：未找到 Real-ESRGAN ncnn 工具（C:\\MinimaxH3\\tools\\realesrgan-ncnn-vulkan），已跳过，保留原文件")
            return False
        self._sr_cancel = False
        self._sr_proc = None
        self.status_var.set("2x 超分中…")
        self.btn_gen.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        if is_img:
            self.log("2x超分：图片生成完成，开始 Real-ESRGAN 2x 超分（animevideov3，自动另存 *_2x.png）…")
        else:
            self.log("2x超分：视频生成完成，开始 Real-ESRGAN 2x 超分（animevideov3，自动另存 *_2x.mp4）…")
        threading.Thread(target=self._run_sr_worker, args=(out,), daemon=True).start()
        return True

    def _run_sr_worker(self, src):
        sr_out, err = None, None
        try:
            if str(src).lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
                sr_out = self._upscale_image_2x(src)
            else:
                sr_out = self._upscale_video_2x(src)
        except Exception as e:
            err = str(e)
        self.root.after(0, lambda: self._sr_done(src, sr_out, err))

    def _upscale_image_2x(self, src):
        """单张图片 Real-ESRGAN 2x 超分，输出同名 *_2x.png。"""
        exe = self.find_upscaler_exe()
        if not exe:
            raise RuntimeError("未找到 Real-ESRGAN ncnn 超分工具")
        if not os.path.exists(src) or os.path.getsize(src) == 0:
            raise RuntimeError("原图不存在或为空")
        tmp = tempfile.mkdtemp(prefix="tela_sr2x_img_")
        tmp_out = os.path.join(tmp, "out.png")
        try:
            self._ui_log("  2x超分：图片 Real-ESRGAN 处理中（animevideov3）…")
            cmd = [exe, "-i", src, "-o", tmp_out, "-s", "2",
                   "-n", "realesr-animevideov3", "-m", os.path.join(os.path.dirname(exe), "models")]
            self._sr_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW)
            tail_lines = []
            try:
                for line in self._sr_proc.stdout:
                    tail_lines.append(line.rstrip())
                    if len(tail_lines) > 20:
                        tail_lines = tail_lines[-20:]
                    if self._sr_cancel:
                        try:
                            self._sr_proc.kill()
                        except Exception:
                            pass
                        break
            finally:
                rc = self._sr_proc.wait()
            self._sr_proc = None
            if self._sr_cancel:
                raise RuntimeError("已停止 2x 超分")
            if rc != 0 or not os.path.exists(tmp_out) or os.path.getsize(tmp_out) == 0:
                raise RuntimeError("Real-ESRGAN 图片超分失败：" + " | ".join(tail_lines)[-400:])
            base, _ = os.path.splitext(src)
            dst = base + "_2x.png"
            shutil.copyfile(tmp_out, dst)
            return dst
        finally:
            self._sr_proc = None
            shutil.rmtree(tmp, ignore_errors=True)

    def _upscale_video_2x(self, src):
        ff = self.find_ffmpeg_exe()
        exe = self.find_upscaler_exe()
        if not ff:
            raise RuntimeError("未找到 ffmpeg")
        if not exe:
            raise RuntimeError("未找到 Real-ESRGAN ncnn 超分工具")
        ffprobe = os.path.join(os.path.dirname(ff), "ffprobe.exe")
        if not os.path.exists(ffprobe):
            ffprobe = shutil.which("ffprobe") or ffprobe
        info = {}
        try:
            cp_i = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=r_frame_rate,width,height",
                 "-of", "default=noprint_wrappers=1", src],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                creationflags=CREATE_NO_WINDOW)
            for line in cp_i.stdout.decode("utf-8", "replace").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    info[k.strip()] = v.strip()
        except Exception:
            pass
        fps = info.get("r_frame_rate") or "24/1"
        if fps in ("0/0", ""):
            fps = "24/1"
        try:
            ac = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=index", "-of", "csv=p=0", src],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                creationflags=CREATE_NO_WINDOW)
            has_audio = bool(ac.stdout.strip())
        except Exception:
            has_audio = False
        tmp = tempfile.mkdtemp(prefix="tela_sr2x_")
        in_dir = os.path.join(tmp, "in")
        out_dir = os.path.join(tmp, "out")
        os.makedirs(in_dir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        try:
            self._ui_log("  2x超分：抽帧中…")
            cp = subprocess.run(
                [ff, "-y", "-v", "error", "-i", src, "-map", "0:v:0",
                 "-fps_mode", "passthrough", os.path.join(in_dir, "f_%08d.png")],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800,
                creationflags=CREATE_NO_WINDOW)
            if cp.returncode != 0:
                raise RuntimeError("抽帧失败：" + cp.stderr.decode("utf-8", "ignore")[-300:])
            n_in = len([x for x in os.listdir(in_dir) if x.lower().endswith(".png")])
            if n_in == 0:
                raise RuntimeError("抽帧数为 0")
            self._ui_log("  2x超分：共 %d 帧，Real-ESRGAN 处理中（2x，animevideov3）…" % n_in)
            cmd = [exe, "-i", in_dir, "-o", out_dir, "-s", "2",
                   "-n", "realesr-animevideov3", "-t", "256", "-j", "1:2:2",
                   "-m", os.path.join(os.path.dirname(exe), "models")]
            self._sr_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW)
            last_bucket = -1
            tail_lines = []
            try:
                for line in self._sr_proc.stdout:
                    tail_lines.append(line.rstrip())
                    if len(tail_lines) > 20:
                        tail_lines = tail_lines[-20:]
                    for piece in re.split(r"[\r\n]+", line):
                        m = re.search(r"(\d+(?:\.\d+)?)\s*%", piece)
                        if m:
                            pct = float(m.group(1))
                            bucket = int(pct // 10)
                            if bucket != last_bucket:
                                last_bucket = bucket
                                self._ui_log("  2x超分进度：%d%%" % int(pct))
                    if self._sr_cancel:
                        try:
                            self._sr_proc.kill()
                        except Exception:
                            pass
                        break
            finally:
                rc = self._sr_proc.wait()
            self._sr_proc = None
            if self._sr_cancel:
                raise RuntimeError("已停止 2x 超分")
            if rc != 0:
                raise RuntimeError("Real-ESRGAN 失败：" + " | ".join(tail_lines)[-400:])
            out_files = sorted(x for x in os.listdir(out_dir) if x.lower().endswith(".png"))
            if len(out_files) != n_in:
                raise RuntimeError("超分输出帧数不符：%d/%d" % (len(out_files), n_in))
            base, _ = os.path.splitext(src)
            dst = base + "_2x.mp4"
            self._ui_log("  2x超分：帧序列合成视频 + 回填原音轨…")
            cmd = [ff, "-y", "-v", "error", "-framerate", fps, "-start_number", "1",
                   "-i", os.path.join(out_dir, "f_%08d.png"), "-i", src, "-map", "0:v:0"]
            if has_audio:
                cmd += ["-map", "1:a:0", "-c:a", "copy"]
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "16",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", dst]
            cp = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=3600, creationflags=CREATE_NO_WINDOW)
            if cp.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) == 0:
                if has_audio:
                    self._ui_log("  [重试] 音频流拷贝失败，改为 AAC 重新编码…")
                    cmd = [ff, "-y", "-v", "error", "-framerate", fps, "-start_number", "1",
                           "-i", os.path.join(out_dir, "f_%08d.png"), "-i", src,
                           "-map", "0:v:0", "-map", "1:a:0",
                           "-c:v", "libx264", "-preset", "medium", "-crf", "16",
                           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                           "-movflags", "+faststart", dst]
                    cp = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        timeout=3600, creationflags=CREATE_NO_WINDOW)
                if cp.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) == 0:
                    raise RuntimeError("超分视频合成失败：" + cp.stderr.decode("utf-8", "ignore")[-300:])
            return dst
        finally:
            self._sr_proc = None
            shutil.rmtree(tmp, ignore_errors=True)

    def _sr_done(self, orig, sr_out, err):
        self._sr_proc = None
        cancelled = bool(self._sr_cancel)
        self._sr_cancel = False
        self.btn_gen.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        if sr_out and os.path.exists(sr_out) and os.path.getsize(sr_out) > 0:
            self.status_var.set("完成 ✓ (2x 超分)")
            self.log("✓ 2x 超分完成: %s  (%d KB)" % (sr_out, os.path.getsize(sr_out) / 1024))
            if self.open_after_var.get():
                try:
                    os.startfile(sr_out)
                except Exception:
                    pass
            return
        if cancelled:
            self.status_var.set("已停止")
            self.log("已停止 2x 超分，保留原文件：%s" % orig)
            return
        self.status_var.set("完成（超分失败）")
        self.log("✗ 2x 超分失败：%s；保留原文件：%s" % (err or "未知错误", orig))
        if self.open_after_var.get():
            try:
                os.startfile(orig)
            except Exception:
                pass

    def _render_done(self, rc, out):
        self.render_proc = None
        self._long_running = False
        if rc == 0 and out and os.path.exists(out) and os.path.getsize(out) > 0:
            self.log("✓ 生成完成: %s  (%d KB)" % (out, os.path.getsize(out) / 1024))
            if self._maybe_start_upscale(out):
                return
            self.status_var.set("完成 ✓")
            self.btn_gen.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            if self.open_after_var.get():
                try:
                    os.startfile(out)
                except Exception:
                    pass
        else:
            self.btn_gen.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.status_var.set("渲染失败")
            self.log("✗ 渲染失败 (exit %s)" % rc)

    def stop_render(self):
        if getattr(self, "_long_running", False):
            self._long_cancel = True
        sp = getattr(self, "_sr_proc", None)
        if sp is not None:
            self._sr_cancel = True
            try:
                sp.kill()
            except Exception:
                pass
            self.log("已请求停止 2x 超分")
        p = self.render_proc
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
            self.log("已请求停止渲染")

    # ---------- 服务 ----------
    def start_server(self):
        if self.serve_proc is not None:
            return
        if not os.path.exists(TELA):
            messagebox.showerror("缺少 tela", "未找到 %s" % TELA)
            return
        cmd = [
            TELA, "serve", "--preset", PRESET,
            "--quant", "dit=int8", "--quant", "text=int8", "--quant", "vae-video-dec=int8",
            "--listen", "127.0.0.1:8765",
        ]
        self.log("$ " + " ".join(cmd))
        try:
            self.serve_proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:
            self.serve_proc = None
            messagebox.showerror("启动失败", str(e))
            return
        self.btn_srv.configure(state="disabled")
        self.btn_srv_stop.configure(state="normal")
        self.log("本地服务启动中：http://127.0.0.1:8765")
        threading.Thread(target=self._pump_serve, daemon=True).start()

    def _pump_serve(self):
        proc = self.serve_proc
        try:
            stream = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline=None)
            for line in stream:
                self._ui_log(line.rstrip())
        except Exception as e:
            self._ui_log("[服务输出读取失败] %s" % e)
        proc.wait()
        self.root.after(0, self._serve_done)

    def _serve_done(self):
        self.serve_proc = None
        self.btn_srv.configure(state="normal")
        self.btn_srv_stop.configure(state="disabled")
        self.log("本地服务已停止")

    def stop_server(self):
        p = self.serve_proc
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    # ---------- 杂项 ----------
    def check_env(self):
        up = self.find_upscaler_exe()
        self.log("2x 超分工具：" + (up if up else "未找到（可选安装 Real-ESRGAN ncnn 到 C:\\MinimaxH3\\tools\\realesrgan-ncnn-vulkan）"))
        def work():
            try:
                r = subprocess.run([TELA, "doctor"], capture_output=True, timeout=120)
                text = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
                self._ui_log("=== tela doctor ===")
                self._ui_log(text.strip())
            except Exception as e:
                self._ui_log("[doctor 失败] %s" % e)
        threading.Thread(target=work, daemon=True).start()

    def on_close(self):
        for p in (self.render_proc, self.serve_proc, getattr(self, "_sr_proc", None)):
            if p is not None:
                try:
                    p.kill()
                except Exception:
                    pass
        self.root.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

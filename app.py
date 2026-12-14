import asyncio
import base64
import hashlib
import math
import os
import random
import re
import threading
import unicodedata
from flask import Flask, jsonify, render_template_string, request, send_file

try:
    import edge_tts
except ImportError:
    edge_tts = None

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "tts_cache")
NINE_HUNDRED_FILE = os.path.join(BASE_DIR, "900.txt")
NOTE_FILE = os.path.join(BASE_DIR, "\u65b0\u6982\u5ff5\u5355\u8bcd\u7b14\u8bb0.txt")
WORDS_FILE = os.path.join(BASE_DIR, "words.txt")

CHUNK_SIZE = 15  # 场景内超过 15 句时，按每 15 句拆为一个子段落

try:
    os.makedirs(CACHE_DIR, exist_ok=True)
except Exception:
    pass

DEFAULT_BANK = [
    ("excuse", "Lesson 1", "Lesson 1"),
    ("handbag", "Lesson 1", "Lesson 1"),
    ("umbrella", "Lesson 3", "Lesson 3"),
    ("practice", "Practice", "Default"),
    ("understand", "Understand", "Default"),
]

ACCENT_VOICES = {
    "us": "en-US-JennyNeural",
    "uk": "en-GB-SoniaNeural",
}
DEFAULT_ACCENT = "us"

RATE_MAP = {
    "normal": "+0%",
    "slow": "-25%",
}
DEFAULT_RATE_MODE = "normal"

_gen_lock = threading.Lock()
_state_lock = threading.Lock()

# 匹配中文章节标题，如：一、Greetings 问候语、六十一、Construction And Industry施工
CHAPTER_HEADING_RE = re.compile(
    r"^[一二三四五六七八九十百千万零〇]+\s*[、．.]\s*(.+)$"
)
# 匹配编号句子行，如：1. Hello! Hi! 你好！
NUMBERED_LINE_RE = re.compile(r"^\d+\s*[\.．、)]\s*(.+)$")


def normalize_dictation_text(text: str) -> str:
    """听写判分归一化：忽略大小写、标点符号和多余空格，统一撇号形态"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).lower()
    s = re.sub(r"[’‘`´]", "'", s)
    s = re.sub(r"[^a-z0-9'\s]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_answer_match(raw_input: str, target_en: str) -> bool:
    """支持整句匹配，也支持同一行包含多组变体/短句时的单句匹配"""
    user_norm = normalize_dictation_text(raw_input)
    if not user_norm:
        return False

    target_norm = normalize_dictation_text(target_en)
    if user_norm == target_norm:
        return True

    variants = re.split(r"(?:\s{2,}|[.!?]+(?:\s+|$)|/|｜)", target_en)
    for v in variants:
        v_norm = normalize_dictation_text(v)
        if v_norm and len(v_norm) >= 2 and user_norm == v_norm:
            return True
    return False


def resolve_voice(accent: str | None) -> str:
    key = (accent or DEFAULT_ACCENT).strip().lower()
    return ACCENT_VOICES.get(key, ACCENT_VOICES[DEFAULT_ACCENT])


def resolve_rate_arg(rate_mode: str | None) -> str:
    key = (rate_mode or DEFAULT_RATE_MODE).strip().lower()
    return RATE_MAP.get(key, RATE_MAP[DEFAULT_RATE_MODE])


def resolve_order_mode(order_mode: str | None) -> str:
    key = (order_mode or "sequential").strip().lower()
    return "shuffle" if key == "shuffle" else "sequential"


def strip_leading_number(text: str) -> str:
    """去掉句子最开头的题号/序号（如 '1. Hello! Hi!' -> 'Hello! Hi!'）"""
    s = unicodedata.normalize("NFKC", text or "").strip()
    # 先去掉开头形如 "1."、"1、"、"1)"、"(1)"、"1 " 的序号前缀
    s = re.sub(r"^[\(\[\s]*\d+\s*[\)\]\.．、:：\-–—]+\s*", "", s).strip()
    s = re.sub(r"^\d+\s+(?=[A-Za-z])", "", s).strip()
    return s


def clean_text_for_tts(text: str) -> str:
    """朗读前净化：确保不先念出 'one' 这类开头的题号数字，直接念句子"""
    s = strip_leading_number(text)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def split_en_zh_from_line(content: str) -> tuple[str, str]:
    """从类似 '1. Hello!    Hi! 你好！' 或 'apple | 苹果' 中分离英文与中文"""
    if "|" in content:
        en, zh = [p.strip() for p in content.split("|", 1)]
        en = re.sub(r"[\u4e00-\u9fff（【《“‘].*$", "", en).strip()
        return strip_leading_number(en), zh

    m = re.search(r"[\u4e00-\u9fff（【《“‘]", content)
    if m:
        en_part = content[: m.start()].strip()
        zh_part = content[m.start() :].strip()
        return strip_leading_number(en_part), zh_part

    return strip_leading_number(content.strip()), ""


def is_valid_english_sentence(text: str) -> bool:
    """确保待朗读/听写内容是真正的英文句子，而不是章节标题或纯数字/符号"""
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        return False
    if re.search(r"[\u4e00-\u9fff]", cleaned):
        return False
    if not re.search(r"[A-Za-z]", cleaned):
        return False
    return True


def parse_900_style_file(path: str) -> list[tuple[str, str, str]]:
    """
    解析 900.txt 格式：
    - 跳过目录页与所有 '一、...' 章节标题行（标题仅作分组名，绝不作为朗读句子）
    - 按每个场景主题分组；若某个场景超过 CHUNK_SIZE (15) 句，则每 15 句拆成一个子段落
    """
    sections: list[tuple[str, list[tuple[str, str]]]] = []
    current_section_title = ""
    current_sentences: list[tuple[str, str]] = []

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line in ("目录", "海外操作人员日常用语900句"):
                continue

            if CHAPTER_HEADING_RE.match(line):
                if current_section_title and current_sentences:
                    sections.append((current_section_title, current_sentences))
                current_section_title = line
                current_sentences = []
                continue

            num_match = NUMBERED_LINE_RE.match(line)
            if num_match:
                if not current_section_title:
                    continue
                body = num_match.group(1).strip()
                en, zh = split_en_zh_from_line(body)
                if is_valid_english_sentence(en):
                    current_sentences.append((en, zh))
                continue

            if current_section_title or "|" in line:
                en, zh = split_en_zh_from_line(line)
                if is_valid_english_sentence(en):
                    current_sentences.append((en, zh))

    if current_section_title and current_sentences:
        sections.append((current_section_title, current_sentences))

    if not sections:
        return []

    items: list[tuple[str, str, str]] = []
    for sec_title, sents in sections:
        total_in_sec = len(sents)
        if total_in_sec <= CHUNK_SIZE:
            lesson_name = sec_title
            for idx, (en, zh) in enumerate(sents, start=1):
                clean_en = strip_leading_number(en)
                hint = f"{zh} ({idx}/{total_in_sec})" if zh else f"{lesson_name} ({idx}/{total_in_sec})"
                items.append((clean_en, hint, lesson_name))
        else:
            part_total = math.ceil(total_in_sec / CHUNK_SIZE)
            for p_idx in range(part_total):
                start_i = p_idx * CHUNK_SIZE
                end_i = min((p_idx + 1) * CHUNK_SIZE, total_in_sec)
                sub_sents = sents[start_i:end_i]
                lesson_name = f"{sec_title} [{p_idx + 1}/{part_total} · {end_i - start_i}句]"
                for local_idx, (en, zh) in enumerate(sub_sents, start=1):
                    clean_en = strip_leading_number(en)
                    hint = (
                        f"{zh} ({local_idx}/{len(sub_sents)})"
                        if zh
                        else f"{lesson_name} ({local_idx}/{len(sub_sents)})"
                    )
                    items.append((clean_en, hint, lesson_name))

    return items


def parse_generic_bank_file(path: str) -> list[tuple[str, str, str]]:
    """兼容普通词库/笔记文件（有 Lesson 标记按 Lesson 分，无标记每 15 句分一课）"""
    raw_entries: list[tuple[str, str, str | None]] = []
    explicit_lesson: str | None = None
    has_explicit_lesson = False

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("lesson "):
                explicit_lesson = line
                has_explicit_lesson = True
                continue
            if CHAPTER_HEADING_RE.match(line):
                continue
            if "|" in line:
                en, zh = [p.strip() for p in line.split("|", 1)]
                en = re.sub(r"[\u4e00-\u9fff（【《“‘].*$", "", en).strip()
                en = strip_leading_number(en)
            else:
                en, zh = split_en_zh_from_line(line)
            if is_valid_english_sentence(en):
                raw_entries.append((en, zh, explicit_lesson))

    if not raw_entries:
        return []

    if has_explicit_lesson:
        return [
            (en, f"{zh} ({les or 'General'})" if zh else f"NCE ({les or 'General'})", les or "General")
            for en, zh, les in raw_entries
        ]

    items: list[tuple[str, str, str]] = []
    total_chunks = math.ceil(len(raw_entries) / CHUNK_SIZE)
    width = max(2, len(str(total_chunks)))
    for idx, (en, zh, _) in enumerate(raw_entries):
        chunk_idx = idx // CHUNK_SIZE
        start_no = chunk_idx * CHUNK_SIZE + 1
        end_no = min((chunk_idx + 1) * CHUNK_SIZE, len(raw_entries))
        lesson_name = f"第{chunk_idx + 1:0{width}d}课 (句{start_no}-{end_no})"
        hint = f"{zh} · {lesson_name}" if zh else f"{lesson_name}"
        items.append((en, hint, lesson_name))
    return items


def load_all_items() -> list[tuple[str, str, str]]:
    if os.path.exists(NINE_HUNDRED_FILE):
        try:
            items = parse_900_style_file(NINE_HUNDRED_FILE)
            if items:
                return items
        except Exception as e:
            print("900.txt load error:", e)
    if os.path.exists(NOTE_FILE):
        try:
            items = parse_generic_bank_file(NOTE_FILE)
            if items:
                return items
        except Exception as e:
            print("Note load error:", e)
    if os.path.exists(WORDS_FILE):
        try:
            items = parse_generic_bank_file(WORDS_FILE)
            if items:
                return items
        except Exception as e:
            print("Words load error:", e)
    return DEFAULT_BANK.copy()


def get_source_label() -> str:
    if os.path.exists(NINE_HUNDRED_FILE):
        return "900.txt (930句按场景/15句分课)"
    if os.path.exists(NOTE_FILE):
        return "NCE Note TXT"
    if os.path.exists(WORDS_FILE):
        return "words.txt"
    return "Default Bank"


GAME_STATE = {
    "score": 0,
    "combo": 0,
    "selected_lesson": "",
    "order_mode": "sequential",
    "lessons": [],
    "queue": [],
    "word_count": 0,
    "current_word": "",
    "current_meaning": "",
    "status": "playing",
    "last_feedback": "",
    "last_correct": None,
    "audio_nonce": 0,
    "source_name": "Default Bank",
}


def start_new_game_state(lesson_filter: str | None = None, order_mode: str | None = None):
    all_items = load_all_items()
    lessons: list[str] = []
    for _, _, les in all_items:
        if les not in lessons:
            lessons.append(les)

    if order_mode is not None:
        GAME_STATE["order_mode"] = resolve_order_mode(order_mode)

    if lesson_filter is not None and lesson_filter != "":
        GAME_STATE["selected_lesson"] = lesson_filter
    elif not GAME_STATE["selected_lesson"] and lessons:
        GAME_STATE["selected_lesson"] = lessons[0]

    active_filter = GAME_STATE["selected_lesson"]
    if active_filter and active_filter != "ALL":
        pool = [(w, m) for (w, m, les) in all_items if les == active_filter]
        if not pool:
            GAME_STATE["selected_lesson"] = lessons[0] if lessons else "ALL"
            if GAME_STATE["selected_lesson"] == "ALL":
                pool = [(w, m) for (w, m, _) in all_items]
            else:
                pool = [(w, m) for (w, m, les) in all_items if les == GAME_STATE["selected_lesson"]]
    else:
        pool = [(w, m) for (w, m, _) in all_items]

    ordered = pool.copy()
    if GAME_STATE["order_mode"] == "shuffle":
        random.shuffle(ordered)

    GAME_STATE["source_name"] = get_source_label()
    GAME_STATE["lessons"] = lessons
    GAME_STATE["score"] = 0
    GAME_STATE["combo"] = 0
    GAME_STATE["queue"] = ordered
    GAME_STATE["word_count"] = len(ordered)
    GAME_STATE["status"] = "playing"
    GAME_STATE["last_feedback"] = ""
    GAME_STATE["last_correct"] = None
    GAME_STATE["audio_nonce"] += 1
    if GAME_STATE["queue"]:
        GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
    else:
        GAME_STATE["current_word"], GAME_STATE["current_meaning"] = "", ""


with _state_lock:
    start_new_game_state(None, "sequential")


def get_cached_mp3_path(text: str, voice: str, rate_arg: str) -> str:
    cleaned = clean_text_for_tts(text)
    key = hashlib.md5(f"v3:{voice}:{rate_arg}:{cleaned}".encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, f"{key}.mp3")


def ensure_audio_sync(text: str, voice: str, rate_arg: str) -> str:
    if not is_valid_english_sentence(text):
        raise ValueError(f"Invalid English text for TTS: {text!r}")
    spoken_text = clean_text_for_tts(text)
    out_path = get_cached_mp3_path(spoken_text, voice, rate_arg)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
        return out_path
    if edge_tts is None:
        raise RuntimeError("edge-tts not installed")
    with _gen_lock:
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return out_path

        async def _save():
            comm = edge_tts.Communicate(spoken_text, voice, rate=rate_arg)
            await comm.save(out_path)

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_save())
        finally:
            loop.close()
    return out_path


_RAW_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Dictation Cloud</title>
  <style>
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
      background: #121820;
      color: #f3f6fa;
      min-height: 100vh;
      display: flex;
      justify-content: center;
      padding: 14px;
    }
    .card {
      width: 100%;
      max-width: 440px;
      background: #1c2531;
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 12px 30px rgba(0,0,0,0.35);
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .topbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: #253140;
      padding: 10px 14px;
      border-radius: 12px;
      font-weight: 700;
      font-size: 15px;
    }
    .subbar {
      display: flex;
      justify-content: space-between;
      color: #9fb0c3;
      font-size: 12px;
    }
    .controls-row {
      display: flex;
      gap: 8px;
      align-items: center;
    }
    select {
      flex: 1;
      background: #121820;
      color: #e2ecf7;
      border: 1px solid #35475e;
      border-radius: 10px;
      padding: 8px 10px;
      font-size: 13px;
      outline: none;
    }
    .select-compact {
      flex: 0 0 auto;
      min-width: 112px;
    }
    .btn-mini {
      background: #253140;
      color: #cfe0f5;
      border: 1px solid #38495e;
      border-radius: 10px;
      padding: 8px 11px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
    }
    .btn-mini.active-slow {
      background: #3b4d2b;
      border-color: #84cc16;
      color: #ecfccb;
    }
    .btn-mini.active-seq {
      background: #1e3a5f;
      border-color: #38bdf8;
      color: #e0f2fe;
    }
    .meaning-box {
      background: #232f3e;
      border-radius: 14px;
      padding: 20px 14px;
      text-align: center;
    }
    .meaning-label { font-size: 12px; color: #8fa2b7; margin-bottom: 6px; }
    .meaning-text { font-size: 20px; font-weight: 800; color: #ffffff; line-height: 1.4; }
    .btn {
      width: 100%;
      border: none;
      border-radius: 12px;
      padding: 13px 16px;
      font-size: 16px;
      font-weight: 700;
      cursor: pointer;
      transition: transform 0.08s ease;
    }
    .btn:active { transform: scale(0.98); }
    .btn-audio { background: #2d435e; color: #e8f1fb; }
    .action-row {
      display: flex;
      gap: 8px;
    }
    .btn-submit { flex: 1; background: #22a05b; color: #ffffff; font-size: 17px; }
    .btn-skip {
      flex: 0 0 auto;
      width: auto;
      background: #2b3746;
      color: #cbd5e1;
      padding: 13px 14px;
      font-size: 14px;
    }
    .end-row {
      display: flex;
      gap: 8px;
      margin-top: 4px;
    }
    .btn-restart { flex: 1; background: #3b82f6; color: #ffffff; }
    .btn-next-lesson { flex: 1; background: #10b981; color: #ffffff; }
    input[type="text"] {
      width: 100%;
      padding: 14px 14px;
      font-size: 19px;
      text-align: center;
      border-radius: 12px;
      border: 2px solid #334358;
      background: #121820;
      color: #ffffff;
      outline: none;
    }
    input[type="text"]:focus { border-color: #38bdf8; }
    .feedback {
      min-height: 24px;
      text-align: center;
      font-size: 15px;
      font-weight: 700;
    }
    .ok { color: #34d399; }
    .err { color: #f87171; }
    .tip {
      font-size: 12px;
      color: #7d90a6;
      text-align: center;
      line-height: 1.5;
    }
  </style>
</head>
<body>
  <div class="card">
    <div class="topbar">
      <div id="modeBadge">场景段落闯关</div>
      <div id="scoreInfo">得分: 0 | 连击: 0</div>
    </div>

    <div class="subbar">
      <span id="bestInfo">最高分: 0 | 最高连击: 0</span>
      <span id="remainInfo">本段进度: 0 / 0</span>
    </div>

    <div class="controls-row">
      <select id="lessonSelect" onchange="onLessonChange()"></select>
      <button id="orderBtn" class="btn-mini" onclick="toggleOrderMode()">顺序：按序</button>
      <button class="btn-mini" onclick="reloadBank()">重载词库</button>
    </div>

    <div class="controls-row">
      <select id="accentSelect" class="select-compact" onchange="onAccentChange()">
        <option value="us">美音 (US)</option>
        <option value="uk">英音 (UK)</option>
      </select>
      <button id="speedBtn" class="btn-mini" onclick="toggleSpeed()">语速：正常 (1.0x)</button>
    </div>

    <div class="meaning-box">
      <div class="meaning-label">中文提示</div>
      <div id="meaningText" class="meaning-text">加载中...</div>
    </div>

    <button id="playBtn" class="btn btn-audio" onclick="playAudio()">播放发音 / 重新朗读</button>

    <input id="answerInput" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="输入听到的英文并回车（免标点/免大小写）" />

    <div class="action-row">
      <button id="submitBtn" class="btn btn-submit" onclick="submitAnswer()">提交答案</button>
      <button id="skipBtn" class="btn btn-skip" onclick="skipWord()">跳过</button>
    </div>

    <div id="feedback" class="feedback"></div>

    <div id="endRow" class="end-row" style="display:none;">
      <button id="restartBtn" class="btn btn-restart" onclick="restartGame()">重练本段</button>
      <button id="nextLessonBtn" class="btn btn-next-lesson" onclick="goNextLesson()">下一段 ▶</button>
    </div>

    <div id="sourceTip" class="tip">正在读取词库...</div>
  </div>

  <script>
    let audioPlayer = new Audio();
    let lastNonce = -1;
    let isPlayingNow = false;
    let currentLessons = [];

    function getAccent() {
      const saved = localStorage.getItem("dictation_accent");
      return (saved === "uk" || saved === "us") ? saved : "us";
    }

    function setAccent(val) {
      const normalized = (val === "uk") ? "uk" : "us";
      localStorage.setItem("dictation_accent", normalized);
      document.getElementById("accentSelect").value = normalized;
    }

    function getRateMode() {
      const saved = localStorage.getItem("dictation_rate_mode");
      return (saved === "slow" || saved === "normal") ? saved : "normal";
    }

    function getSavedOrderMode() {
      const saved = localStorage.getItem("dictation_order_mode");
      return (saved === "shuffle" || saved === "sequential") ? saved : "sequential";
    }

    function applyOrderButtonUI(mode) {
      const btn = document.getElementById("orderBtn");
      if (mode === "sequential") {
        btn.textContent = "顺序：按序";
        btn.classList.add("active-seq");
      } else {
        btn.textContent = "顺序：乱序";
        btn.classList.remove("active-seq");
      }
    }

    function applySpeedButtonUI() {
      const mode = getRateMode();
      const btn = document.getElementById("speedBtn");
      if (mode === "slow") {
        btn.textContent = "语速：慢速 (0.75x)";
        btn.classList.add("active-slow");
      } else {
        btn.textContent = "语速：正常 (1.0x)";
        btn.classList.remove("active-slow");
      }
    }

    function toggleSpeed() {
      const nextMode = getRateMode() === "slow" ? "normal" : "slow";
      localStorage.setItem("dictation_rate_mode", nextMode);
      applySpeedButtonUI();
      if (isPlayingNow) {
        playAudio();
      }
    }

    async function toggleOrderMode() {
      const nextMode = getSavedOrderMode() === "sequential" ? "shuffle" : "sequential";
      localStorage.setItem("dictation_order_mode", nextMode);
      applyOrderButtonUI(nextMode);

      const les = document.getElementById("lessonSelect").value || "";
      const res = await fetch("/api/lesson", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lesson: les, order_mode: nextMode })
      });
      const data = await res.json();
      lastNonce = -1;
      renderState(data, true);
      document.getElementById("feedback").textContent =
        nextMode === "sequential" ? "已切换为按序听写" : "已切换为乱序听写";
      document.getElementById("feedback").className = "feedback ok";
      document.getElementById("answerInput").focus();
    }

    function onAccentChange() {
      setAccent(document.getElementById("accentSelect").value);
      if (isPlayingNow) {
        playAudio();
      }
    }

    function getLocalBest() {
      return {
        bestScore: parseInt(localStorage.getItem("dictation_best_score") || "0", 10) || 0,
        bestCombo: parseInt(localStorage.getItem("dictation_best_combo") || "0", 10) || 0
      };
    }

    function updateLocalBest(score, combo) {
      const cur = getLocalBest();
      const nextScore = Math.max(cur.bestScore, score || 0);
      const nextCombo = Math.max(cur.bestCombo, combo || 0);
      localStorage.setItem("dictation_best_score", String(nextScore));
      localStorage.setItem("dictation_best_combo", String(nextCombo));
      return { bestScore: nextScore, bestCombo: nextCombo };
    }

    function renderLessons(lessons, selected, orderMode) {
      currentLessons = lessons || [];
      const sel = document.getElementById("lessonSelect");
      const isSeq = (orderMode === "sequential");
      sel.innerHTML = "";

      currentLessons.forEach(les => {
        const opt = document.createElement("option");
        opt.value = les;
        opt.textContent = les;
        sel.appendChild(opt);
      });

      const allOpt = document.createElement("option");
      allOpt.value = "ALL";
      allOpt.textContent = isSeq ? "全部 930 句（整库按序）" : "全部 930 句（整库乱序）";
      sel.appendChild(allOpt);

      if (selected && Array.from(sel.options).some(o => o.value === selected)) {
        sel.value = selected;
      } else if (currentLessons.length > 0) {
        sel.value = currentLessons[0];
      } else {
        sel.value = "ALL";
      }
    }

    function renderState(data, autoPlayIfNew = false) {
      const best = updateLocalBest(data.score, data.combo);
      const orderMode = data.order_mode || getSavedOrderMode();
      localStorage.setItem("dictation_order_mode", orderMode);
      applyOrderButtonUI(orderMode);

      isPlayingNow = (data.status === "playing");

      const doneCount = Math.max(0, (data.word_count || 0) - (data.remaining || 0));
      document.getElementById("scoreInfo").textContent = `得分: ${data.score} | 连击: ${data.combo}`;
      document.getElementById("bestInfo").textContent = `最高分: ${best.bestScore} | 最高连击: ${best.bestCombo}`;
      document.getElementById("remainInfo").textContent = `已完成: ${doneCount} / ${data.word_count}（剩 ${data.remaining}）`;
      document.getElementById("meaningText").textContent = data.current_meaning || "本段已完成！";
      document.getElementById("sourceTip").textContent =
        `${data.source_name}（共 ${currentLessons.length} 段）· ${orderMode === "sequential" ? "按序" : "乱序"}`;

      renderLessons(data.lessons, data.selected_lesson, orderMode);

      const fb = document.getElementById("feedback");
      fb.textContent = data.last_feedback || "";
      fb.className = "feedback " + (data.last_correct === true ? "ok" : data.last_correct === false ? "err" : "");

      const input = document.getElementById("answerInput");
      const submitBtn = document.getElementById("submitBtn");
      const skipBtn = document.getElementById("skipBtn");
      const endRow = document.getElementById("endRow");
      const nextLessonBtn = document.getElementById("nextLessonBtn");

      const curLes = document.getElementById("lessonSelect").value;
      const curIdx = currentLessons.indexOf(curLes);
      const hasNextLesson = (curIdx >= 0 && curIdx < currentLessons.length - 1);
      nextLessonBtn.style.display = hasNextLesson ? "block" : "none";

      if (data.status !== "playing") {
        input.disabled = true;
        submitBtn.disabled = true;
        skipBtn.disabled = true;
        endRow.style.display = "flex";
      } else {
        input.disabled = false;
        submitBtn.disabled = false;
        skipBtn.disabled = false;
        endRow.style.display = "none";
      }

      if (autoPlayIfNew && data.status === "playing" && data.audio_nonce !== lastNonce) {
        lastNonce = data.audio_nonce;
        playAudio();
      }
    }

    async function initApp() {
      const savedOrder = getSavedOrderMode();
      applyOrderButtonUI(savedOrder);
      const res = await fetch("/api/state");
      const data = await res.json();
      renderState(data, true);
    }

    async function fetchState(autoPlayIfNew = false) {
      const res = await fetch("/api/state");
      const data = await res.json();
      renderState(data, autoPlayIfNew);
    }

    function playAudio() {
      const t = Date.now();
      const accent = encodeURIComponent(getAccent());
      const rate = encodeURIComponent(getRateMode());
      audioPlayer.pause();
      audioPlayer.src = `/api/audio?accent=${accent}&rate=${rate}&t=${t}`;
      audioPlayer.play().catch(() => {});
    }

    async function submitAnswer() {
      const input = document.getElementById("answerInput");
      const ans = input.value.trim();
      if (!ans) return;

      const res = await fetch("/api/answer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ answer: ans })
      });
      const data = await res.json();
      input.value = "";
      renderState(data, false);

      if (data.status === "playing") {
        setTimeout(() => {
          fetchState(true);
          input.focus();
        }, data.last_correct ? 650 : 1400);
      }
    }

    async function skipWord() {
      const res = await fetch("/api/skip", { method: "POST" });
      const data = await res.json();
      document.getElementById("answerInput").value = "";
      renderState(data, true);
      document.getElementById("answerInput").focus();
    }

    async function restartGame() {
      const orderMode = getSavedOrderMode();
      const les = document.getElementById("lessonSelect").value || "";
      const res = await fetch("/api/restart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lesson: les, order_mode: orderMode })
      });
      const data = await res.json();
      lastNonce = -1;
      renderState(data, true);
      document.getElementById("answerInput").focus();
    }

    async function goNextLesson() {
      const curLes = document.getElementById("lessonSelect").value;
      const idx = currentLessons.indexOf(curLes);
      if (idx >= 0 && idx < currentLessons.length - 1) {
        const nextLes = currentLessons[idx + 1];
        document.getElementById("lessonSelect").value = nextLes;
        await onLessonChange();
      }
    }

    async function onLessonChange() {
      const les = document.getElementById("lessonSelect").value;
      const orderMode = getSavedOrderMode();
      const res = await fetch("/api/lesson", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lesson: les, order_mode: orderMode })
      });
      const data = await res.json();
      lastNonce = -1;
      renderState(data, true);
      document.getElementById("answerInput").focus();
    }

    async function reloadBank() {
      const les = document.getElementById("lessonSelect").value;
      const orderMode = getSavedOrderMode();
      const res = await fetch("/api/reload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lesson: les, order_mode: orderMode })
      });
      const data = await res.json();
      lastNonce = -1;
      renderState(data, true);
      document.getElementById("feedback").textContent = `已重载（本段 ${data.word_count} 句）`;
      document.getElementById("feedback").className = "feedback ok";
    }

    document.getElementById("answerInput").addEventListener("keydown", function(e) {
      if (e.key === "Enter") {
        e.preventDefault();
        submitAnswer();
      }
    });

    setAccent(getAccent());
    applySpeedButtonUI();
    initApp();
  </script>
</body>
</html>"""

_HTML_B64 = base64.b64encode(_RAW_HTML.encode("utf-8")).decode("ascii")
HTML_TEMPLATE = base64.b64decode(_HTML_B64).decode("utf-8")


def serialize_state():
    return {
        "score": GAME_STATE["score"],
        "combo": GAME_STATE["combo"],
        "selected_lesson": GAME_STATE["selected_lesson"],
        "order_mode": GAME_STATE["order_mode"],
        "lessons": GAME_STATE["lessons"],
        "remaining": len(GAME_STATE["queue"]),
        "word_count": GAME_STATE["word_count"],
        "current_meaning": GAME_STATE["current_meaning"],
        "status": GAME_STATE["status"],
        "last_feedback": GAME_STATE["last_feedback"],
        "last_correct": GAME_STATE["last_correct"],
        "audio_nonce": GAME_STATE["audio_nonce"],
        "source_name": GAME_STATE["source_name"],
    }


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/api/state")
def api_state():
    with _state_lock:
        return jsonify(serialize_state())


@app.route("/api/audio")
def api_audio():
    with _state_lock:
        word = GAME_STATE.get("current_word", "").strip()
    if not is_valid_english_sentence(word):
        return "No valid English sentence", 404
    accent = request.args.get("accent", DEFAULT_ACCENT)
    rate_mode = request.args.get("rate", DEFAULT_RATE_MODE)
    voice = resolve_voice(accent)
    rate_arg = resolve_rate_arg(rate_mode)
    try:
        mp3_path = ensure_audio_sync(word, voice, rate_arg)
        return send_file(mp3_path, mimetype="audio/mpeg")
    except Exception as e:
        return f"Audio error: {e}", 500


@app.route("/api/answer", methods=["POST"])
def api_answer():
    with _state_lock:
        if GAME_STATE["status"] != "playing":
            return jsonify(serialize_state())
        payload = request.get_json(silent=True) or {}
        raw_input = str(payload.get("answer", "")).strip()
        if not raw_input:
            return jsonify(serialize_state())
        if is_answer_match(raw_input, GAME_STATE["current_word"]):
            GAME_STATE["combo"] += 1
            points = 10 + (GAME_STATE["combo"] - 1) * 5
            GAME_STATE["score"] += points
            GAME_STATE["last_correct"] = True
            GAME_STATE["last_feedback"] = f"+{points} pts (Combo {GAME_STATE['combo']})"
            if GAME_STATE["queue"]:
                GAME_STATE["queue"].pop(0)
            if not GAME_STATE["queue"]:
                GAME_STATE["status"] = "won"
                GAME_STATE["current_word"] = ""
                GAME_STATE["current_meaning"] = "本段通关！"
                GAME_STATE["last_feedback"] = f"Final Score: {GAME_STATE['score']}"
            else:
                GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
                GAME_STATE["audio_nonce"] += 1
        else:
            GAME_STATE["combo"] = 0
            GAME_STATE["last_correct"] = False
            GAME_STATE["last_feedback"] = f"Wrong! Answer: {GAME_STATE['current_word']}"
            if GAME_STATE["queue"]:
                failed = GAME_STATE["queue"].pop(0)
                GAME_STATE["queue"].append(failed)
                GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
                GAME_STATE["audio_nonce"] += 1
        return jsonify(serialize_state())


@app.route("/api/skip", methods=["POST"])
def api_skip():
    with _state_lock:
        if GAME_STATE["status"] != "playing" or not GAME_STATE["queue"]:
            return jsonify(serialize_state())
        skipped_word = GAME_STATE["current_word"]
        GAME_STATE["combo"] = 0
        GAME_STATE["last_correct"] = None
        GAME_STATE["last_feedback"] = f"Skipped: {skipped_word}"
        item = GAME_STATE["queue"].pop(0)
        GAME_STATE["queue"].append(item)
        GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
        GAME_STATE["audio_nonce"] += 1
        return jsonify(serialize_state())


@app.route("/api/restart", methods=["POST"])
def api_restart():
    payload = request.get_json(silent=True) or {}
    les = payload.get("lesson")
    order_mode = payload.get("order_mode")
    with _state_lock:
        start_new_game_state(
            str(les) if les else None,
            str(order_mode) if order_mode else None,
        )
        return jsonify(serialize_state())


@app.route("/api/lesson", methods=["POST"])
def api_lesson():
    payload = request.get_json(silent=True) or {}
    les = str(payload.get("lesson", "")).strip()
    order_mode = payload.get("order_mode")
    with _state_lock:
        start_new_game_state(
            les if les else None,
            str(order_mode) if order_mode else None,
        )
        return jsonify(serialize_state())


@app.route("/api/reload", methods=["POST"])
def api_reload():
    payload = request.get_json(silent=True) or {}
    les = payload.get("lesson")
    order_mode = payload.get("order_mode")
    with _state_lock:
        start_new_game_state(
            str(les) if les else None,
            str(order_mode) if order_mode else None,
        )
        return jsonify(serialize_state())


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)

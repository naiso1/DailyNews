import sys
sys.stdout.reconfigure(encoding='utf-8')

import os
import time
import pandas as pd
import requests
import feedparser
from bs4 import BeautifulSoup
from urllib.parse import urlparse, quote, urljoin, parse_qs
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from dateutil import parser
import difflib
import json
import csv
from openpyxl import load_workbook
from collections import Counter
import math
import re
import base64
import hashlib
import subprocess
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from io import BytesIO

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from dailynews.editions import get_edition
from dailynews import exterior as exterior_rules
from dailynews import exterior_scope, exterior_papers
from dailynews import event_collection
from dailynews.article_text import ARTICLE_TEXT_VERSION, decode_html, is_error_page, unusable_text, trim_article_noise
from dailynews.collection_digest import collection_window, published_news, published_issue, published_row
from dailynews.publication_language import SummaryQuarantineError, summary_language_problem as base_summary_language_problem
from dailynews.deduplication import normalize_article_url, recent_title_history, same_story, deduplicate_articles
from dailynews.editorial_policy import (POLICY_VERSION, EVIDENCE_COLUMNS, apply_policy as apply_editorial_policy,
                                        extract_evidence, exterior_scope_rules)
from dailynews.feedback_snapshot import load_feedback_snapshot
from dailynews.interior_vehicle_scope import motorcycle_exclusion, POLICY_VERSION as INTERIOR_VEHICLE_SCOPE_VERSION
from dailynews.source_policy import is_excluded_source, filter_sources

EDITION = get_edition()

# --- Settings paths ---
API_KEYS_PATH = ROOT / "ニュース収集" / "api_keys.json"
DEPT_SETTINGS_PATH = EDITION.collection_settings_path
PROMPT_PATH = EDITION.collection_prompt_path
PROMPT_TEXT = ""

# Defaults (can be overridden by department_settings.json)
RSS_FEEDS = []
COUNTRY_SETTINGS = {}
INTERIOR_KEYWORDS = []
INTERIOR_KEYWORDS_LOWER = []
SYNONYM_GROUPS = []
SUBJECT_NAME = "\u5185\u88c5"
PHOTO_TARGET_LABEL = "\u8eca\u5185\u88c5"
DEPARTMENT = os.environ.get("DAILYNEWS_EDITION", os.environ.get("DEPARTMENT", "interior"))
TARGET_DATE_ONLY_YESTERDAY = True

# Output files
EXCEL_FILE = str(EDITION.runtime_dir / "search_results.csv")
LEGACY_EXCEL_FILE = str(EDITION.runtime_dir / "search_results.xlsx")
SOURCE_FETCH_COUNTS = {"attempted": 0, "succeeded": 0}
TARGET_DATES_RUN = []
SHEET2_RESULT = None
COLLECTION_METRICS = {}
EDITORIAL_FEEDBACK_CACHE = {}
JST = timezone(timedelta(hours=9))

# Output columns
OUTPUT_COLUMNS = [
    "\u56fd",
    "\u691c\u7d22\u30ef\u30fc\u30c9",
    "\u30bf\u30a4\u30c8\u30eb",
    "\u30bf\u30a4\u30c8\u30eb\uff08\u65e5\u672c\u8a9e\uff09",
    "\u65e5\u4ed8",
    "\u5185\u5bb9",
    "\u5185\u5bb9\uff08\u65e5\u672c\u8a9e\uff09",
    "\u95a2\u9023\u5ea6",
    "\u95a2\u9023\u5ea6\u30b9\u30b3\u30a2",
    "\u5185\u88c5\u95a2\u9023\u5ea6",
    "\u5185\u88c5\u5224\u5b9a\u7406\u7531",
    "内装関連度_原判定",
    "内装判定理由_原判定",
    "\u95a2\u9023\u30ad\u30fc\u30ef\u30fc\u30c9",
    "\u51fa\u5c55\u30b5\u30a4\u30c8",
    "\u753b\u50cfURL",
    "URL",
    "関連URL",
    *EVIDENCE_COLUMNS.values(),
    "採用根拠_状態",
    "\u30bd\u30fc\u30b9",
    "HTML\u53d6\u5f97",
    "LLM\u5224\u5b9a",
    "\u753b\u50cf\u5224\u5b9a",
    "LLM\u5f8c\u51e6\u7406",
    "\u30b9\u30c6\u30fc\u30bf\u30b9",
]
BASE_OUTPUT_COLUMNS = list(OUTPUT_COLUMNS)
EXTERIOR_EDITORIAL_COLUMNS = ["記事区分", "トレンド分類", "外装関連区分", "外装技術根拠", "外装応用仮説", "外装選定基準", *exterior_papers.PAPER_COLUMNS]

# Request defaults
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36"
}

# Similarity thresholds
SIMILARITY_THRESHOLD = 0.9
SHEET2_SIMILARITY_THRESHOLD = 0.9

TOPIC_TOKEN_STOPWORDS = {
    "発売", "発表", "公開", "改良", "搭載", "追加", "採用", "向上", "強化", "新型", "新車",
    "内装", "車内", "自動車", "モデル", "機能", "装備", "画像", "写真", "価格", "予定",
    "市場", "記事", "技術", "システム", "インチ", "グレード", "インド", "中国", "日本",
    "欧州", "米国", "静粛性", "安全性", "快適性", "販売", "導入", "一部改良",
    "interior", "launch", "revealed", "reveal", "update", "updated", "facelift",
    "new", "car", "cars", "auto", "automotive",
}

SUSPICIOUS_IMAGE_MARKERS = [
    "logo", "icon", "sprite", "favicon", "placeholder", "blank", "spacer", "qrcode",
    "article.gif", "a.gif", "beacon.sina.com.cn", "tracking/article.gif", "thumb_default",
    "app_share_defaut", "app_share_default", "opg_400_400", "google.com/s2/favicons",
    "topbar_app_qrcode", "topbar_miniprogram_qrcode", "/shared_files/ssl/images/logo.png",
    "/logo.svg", "/images/t_", "/images/facebook", "/images/twitter", "/images/google",
    "/images/pinterest",
    # Google News fallback thumbnail. This is not the article image and was
    # previously reused for every item when destination resolution failed.
    "j6_cofbogxhri9im864nl_ligxvsqp2aupskei7z0cnnfdvgumwuy20nuuhkreqyrpy4beeibuc",
]

# LLM defaults
USE_LLM = os.environ.get("USE_LLM", "1").strip().lower() not in {"0", "false", "no"}
LLM_ONLY = False
RESUME_LLM = False
PROCESS_LLM_SKIPPED = False
LLM_ENDPOINT = os.environ.get("LLM_ENDPOINT", "http://127.0.0.1:1234/v1/chat/completions")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen/qwen3.5-9b")
LLM_REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "none")
LLM_TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "300"))
LLM_SAVE_INTERVAL = 0
LLM_CACHE = {}
LLM_IMAGE_CACHE = {}
LLM_ERROR_LOGGED = False
EXTERIOR_REQUIRED_LLM_ERRORS = {"relevance": 0, "score": 0}
LLM_IMAGE_INPUT = os.environ.get("LLM_IMAGE_INPUT", "1").strip().lower() not in {"0", "false", "no"}
LLM_IMAGE_TIMEOUT = 12
LLM_IMAGE_MAX_BYTES = 3_000_000
LLM_IMAGE_MAX_SIZE = 768
LLM_IMAGE_FORMAT = "JPEG"
LMS_EXE = Path.home() / ".lmstudio" / "bin" / "lms.exe"
LLM_CONTEXT_LENGTH = os.environ.get("LLM_CONTEXT_LENGTH", "8192")
LLM_PARALLEL = os.environ.get("LLM_PARALLEL", "1")
LLM_TTL_SECONDS = os.environ.get("LLM_TTL_SECONDS", "900")
LLM_RELOAD_TIMEOUT = int(os.environ.get("LLM_RELOAD_TIMEOUT", "300"))
_LLM_RELOAD_LOCK = threading.Lock()


def _is_loopback_url(url):
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def _llm_models_url():
    marker = "/v1/"
    if marker in LLM_ENDPOINT:
        return LLM_ENDPOINT.split(marker, 1)[0] + "/v1/models"
    return LLM_ENDPOINT.rstrip("/") + "/models"


def _loaded_llm_model_ids():
    from lm_studio_state import loaded_model_ids

    host = LLM_ENDPOINT.split("/v1/", 1)[0].rstrip("/")
    return loaded_model_ids(host)


def _unload_all_llm_models():
    loaded_models = sorted(_loaded_llm_model_ids())
    if not loaded_models:
        return True
    print(f"  [LM Studio] 別モデルを先にアンロード: {loaded_models}")
    try:
        result = subprocess.run(
            [str(LMS_EXE), "unload", "--all"],
            creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            timeout=120,
        )
    except Exception as exc:
        print(f"  ✗ LM Studioモデルのアンロード失敗: {exc}")
        return False
    if result.returncode != 0:
        print(f"  ✗ LM Studioモデルのアンロード終了コード: {result.returncode}")
        return False
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if not _loaded_llm_model_ids():
            print("  [LM Studio] 既存モデルのアンロード完了。")
            return True
        time.sleep(2)
    print(f"  ✗ アンロード後もモデルが残っています: {sorted(_loaded_llm_model_ids())}")
    return False


def _ensure_llm_model_loaded():
    """Reload an idle-evicted LM Studio model before retrying the request."""
    from lm_studio_state import gpu_load_args

    if _loaded_llm_model_ids() == {LLM_MODEL}:
        return True
    if not LMS_EXE.exists():
        print(f"  ✗ LM Studio再ロード不可: lms.exeがありません: {LMS_EXE}")
        return False
    with _LLM_RELOAD_LOCK:
        loaded_models = _loaded_llm_model_ids()
        if loaded_models == {LLM_MODEL}:
            return True
        if loaded_models and not _unload_all_llm_models():
            print("  ✗ 別モデルが残っているため、追加ロードを中止します。")
            return False
        print(
            f"  [LM Studio] モデルが未ロードのため再ロード: {LLM_MODEL} "
            f"(ttl={LLM_TTL_SECONDS}s)"
        )
        try:
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            subprocess.Popen(
                [
                    str(LMS_EXE),
                    "load",
                    LLM_MODEL,
                    "--context-length",
                    LLM_CONTEXT_LENGTH,
                    "--parallel",
                    LLM_PARALLEL,
                    "--ttl",
                    LLM_TTL_SECONDS,
                    *gpu_load_args(),
                    "--yes",
                ],
                creationflags=creationflags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
            )
        except Exception as exc:
            print(f"  ✗ LM Studioモデル再ロード失敗: {exc}")
            return False
        deadline = time.monotonic() + LLM_RELOAD_TIMEOUT
        while time.monotonic() < deadline:
            time.sleep(5)
            if _loaded_llm_model_ids() == {LLM_MODEL}:
                print("  [LM Studio] モデル再ロード完了。LLM処理を再試行します。")
                return True
        print(f"  ✗ LM Studioモデル再ロードが{LLM_RELOAD_TIMEOUT}秒以内に完了しませんでした。")
        return False


def _response_needs_model_reload(resp):
    if resp.status_code not in (400, 404, 503):
        return False
    detail = (resp.text or "").lower()
    return any(
        marker in detail
        for marker in (
            "no models loaded",
            "model_not_found",
            "invalid model identifier",
            "model is not loaded",
        )
    )


def _post_llm(**kwargs):
    if EDITION.id == "exterior" and "json" in kwargs:
        from dailynews.llm_budget import budget_exterior_payload

        # Apply to relevance, score, summary and repair prompts alike. A running
        # collector retains its loaded function; this takes effect next run.
        kwargs["json"] = budget_exterior_payload(kwargs["json"], LLM_CONTEXT_LENGTH)
    if _is_loopback_url(LLM_ENDPOINT):
        session = requests.Session()
        session.trust_env = False
        resp = session.post(LLM_ENDPOINT, **kwargs)
    else:
        resp = requests.post(LLM_ENDPOINT, **kwargs)
    if _response_needs_model_reload(resp) and _ensure_llm_model_loaded():
        if _is_loopback_url(LLM_ENDPOINT):
            return session.post(LLM_ENDPOINT, **kwargs)
        return requests.post(LLM_ENDPOINT, **kwargs)
    return resp

# Summary limits
SUMMARY_TITLE_LIMIT = 50
SUMMARY_TITLE_TARGET = 38
SUMMARY_COMPACT_TITLE_LIMIT = 44
SUMMARY_CONTENT_LIMIT = 150
SUMMARY_HTML_CHARS = 8000
# Japanese runs close to one token per character; with the instructions this
# keeps every prompt inside the 8192-token context the model is loaded with.
LLM_SOURCE_CHAR_BUDGET = int(os.environ.get("LLM_SOURCE_CHAR_BUDGET", "3500"))


def bounded_llm_source(content, html_text=""):
    """Return (content, html_text) sized for one prompt, without sending the
    same article body twice when the stored content already is the body."""
    budget = LLM_SOURCE_CHAR_BUDGET
    content, html_text = str(content or ""), str(html_text or "")
    head = content[:120].strip()
    if html_text and head and head in html_text:
        return max(content, html_text, key=len)[:budget], ""
    content = content[:budget]
    return content, html_text[:max(0, budget - len(content))]

# Feature flags
ENABLE_GOOGLE_NEWS = True
GOOGLE_NEWS_KEYWORD_LIMIT = int(os.environ.get("GOOGLE_NEWS_KEYWORD_LIMIT", "10"))
DUCKDUCKGO_KEYWORD_LIMIT = int(os.environ.get("DUCKDUCKGO_KEYWORD_LIMIT", "16"))
NEWSAPI_KEYWORD_LIMIT = int(os.environ.get("NEWSAPI_KEYWORD_LIMIT", "4"))
USE_PLAYWRIGHT = True
FETCH_MISSING_IMAGES = True
ENRICH_ONLY = False
ENRICH_EXISTING = False
PROGRESS_EVERY = 5
IMAGE_FETCH_TIMEOUT_SECOND = 12
IMAGE_FETCH_WORKERS = 12
OUTPUT_PAPERS_SHEET2 = False

SHEET2_INTERIOR_TERMS = [
    "interior", "cabin", "cockpit", "dashboard", "console", "seat", "seats",
    "steering", "display", "screen", "touchscreen", "infotainment", "hmi",
    "hud", "trim", "panel", "door panel", "upholstery", "leather", "fabric",
    "ambient", "lighting", "comfort", "climate", "hvac", "storage",
    "material", "materials", "software", "digital", "radar", "sensor",
    "内装", "車内", "車室", "座席", "シート", "コックピット", "インパネ",
    "ディスプレイ", "インフォテインメント", "快適", "素材", "センサー",
]
SHEET2_AUTO_TERMS = [
    "car", "cars", "vehicle", "vehicles", "auto", "automotive", "ev",
    "electric", "hybrid", "suv", "sedan", "mpv", "pickup", "van", "model",
    "toyota", "honda", "nissan", "mazda", "subaru", "suzuki", "hyundai",
    "kia", "byd", "tesla", "nio", "xpeng", "volkswagen", "vw", "audi",
    "bmw", "mercedes", "jaguar", "jeep", "land rover", "mitsubishi",
    "自動車", "車", "EV", "ハイブリッド", "SUV", "セダン", "ミニバン",
]
SHEET2_LOW_VALUE_TERMS = [
    "crocs", "forza", "solar roof", "residential solar", "congressional",
    "representative", "debt", "f1 crocs", "game", "gaming",
]

# NewsAPI
NEWSAPI_ENDPOINT = "https://newsapi.org/v2/everything"

# PubMed image marker
PUBMED_META_IMAGE = "pubmed.ncbi.nlm.nih.gov"

# Only papers RSS mode (skip other sources)
ONLY_PAPERS_RSS = os.environ.get("ONLY_PAPERS_RSS", "").lower() in ("1", "true", "yes")

# API keys
NEWSAPI_KEY = os.environ.get("NEWSAPI_KEY", "")

# Columns to drop from output files
DROP_OUTPUT_COLUMNS = [
    "\u8003\u5bdf",
    "\u4f01\u753b\u30a2\u30a4\u30c7\u30a2",
]

# URL check timeout (seconds)
URL_CHECK_TIMEOUT = 5

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# DuckDuckGo Search
try:
    from duckduckgo_search import DDGS
    DDGS_AVAILABLE = True
except ImportError:
    DDGS_AVAILABLE = False
    print("注意: duckduckgo-search がインストールされていません。pip install duckduckgo-search を実行してください。")

try:
    from deep_translator import GoogleTranslator
    TRANSLATOR_AVAILABLE = True
except ImportError:
    TRANSLATOR_AVAILABLE = False
    print("注意: deep-translator がインストールされていません。pip install deep-translator を実行してください。")

try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    print("注意: playwright がインストールされていません。pip install playwright で追加できます。")

# --- 設定 ---
def load_json_file(path):
    try:
        if path and Path(path).exists():
            return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {}

def load_api_keys(path):
    data = load_json_file(path)
    if isinstance(data, dict):
        return data.get("newsapi_key", "") or ""
    return ""

NEWSAPI_KEY = load_api_keys(API_KEYS_PATH) or NEWSAPI_KEY

def apply_department_settings(dept, settings_path):
    """Override RSS_FEEDS/COUNTRY_SETTINGS/INTERIOR_KEYWORDS by department settings."""
    get_edition(dept)
    data = load_json_file(settings_path)
    if not data:
        raise ValueError(f"Missing edition settings: {settings_path}")
    dept_cfg = data.get(dept) if isinstance(data, dict) else None
    if not isinstance(dept_cfg, dict):
        raise ValueError(f"Missing edition {dept!r} in {settings_path}")
    global RSS_FEEDS, COUNTRY_SETTINGS, INTERIOR_KEYWORDS, INTERIOR_KEYWORDS_LOWER
    if isinstance(dept_cfg.get("rss_feeds"), list):
        RSS_FEEDS = dept_cfg["rss_feeds"]
    if isinstance(dept_cfg.get("country_settings"), dict):
        COUNTRY_SETTINGS = dept_cfg["country_settings"]
    if isinstance(dept_cfg.get("keywords"), list):
        INTERIOR_KEYWORDS = dept_cfg["keywords"]
        INTERIOR_KEYWORDS_LOWER = [kw.lower() for kw in INTERIOR_KEYWORDS]
    if isinstance(dept_cfg.get("synonym_groups"), list):
        global SYNONYM_GROUPS
        SYNONYM_GROUPS = dept_cfg["synonym_groups"]
    if isinstance(dept_cfg.get("subject_name"), str) and dept_cfg.get("subject_name"):
        global SUBJECT_NAME
        SUBJECT_NAME = dept_cfg.get("subject_name")
    if isinstance(dept_cfg.get("photo_target_label"), str) and dept_cfg.get("photo_target_label"):
        global PHOTO_TARGET_LABEL
        PHOTO_TARGET_LABEL = dept_cfg.get("photo_target_label")
    if isinstance(dept_cfg.get("prompt_path"), str) and dept_cfg.get("prompt_path"):
        global PROMPT_PATH, PROMPT_TEXT
        configured_prompt = Path(dept_cfg.get("prompt_path"))
        PROMPT_PATH = configured_prompt if configured_prompt.is_absolute() else Path(settings_path).resolve().parent / configured_prompt
        PROMPT_TEXT = ""


def configure_edition(edition_id=None):
    global EDITION, DEPARTMENT, DEPT_SETTINGS_PATH, EXCEL_FILE, LEGACY_EXCEL_FILE, SHEET2_INTERIOR_TERMS, OUTPUT_COLUMNS
    EDITION = get_edition(edition_id)
    DEPARTMENT = EDITION.id
    os.environ["DAILYNEWS_EDITION"] = EDITION.id
    DEPT_SETTINGS_PATH = EDITION.collection_settings_path
    EXCEL_FILE = str(EDITION.runtime_dir / "search_results.csv")
    LEGACY_EXCEL_FILE = str(EDITION.runtime_dir / "search_results.xlsx")
    apply_department_settings(EDITION.id, DEPT_SETTINGS_PATH)
    OUTPUT_COLUMNS = BASE_OUTPUT_COLUMNS + (EXTERIOR_EDITORIAL_COLUMNS if EDITION.id == "exterior" else [])
    if EDITION.id == "exterior":
        SHEET2_INTERIOR_TERMS = list(exterior_rules.PRODUCT_TERMS)
    # Caches contain editorial decisions; never share them between editions.
    for cache in (LLM_CACHE, LLM_IMAGE_CACHE, _summary_cache, _translation_cache, _article_text_cache):
        cache.clear()
    EXTERIOR_REQUIRED_LLM_ERRORS.update(relevance=0, score=0)
    EDITORIAL_FEEDBACK_CACHE.clear()
    return EDITION


def record_exterior_llm_failure(kind, reason):
    if EDITION.id == "exterior" and kind in EXTERIOR_REQUIRED_LLM_ERRORS:
        EXTERIOR_REQUIRED_LLM_ERRORS[kind] += 1
        print(f"  [LLM_REQUIRED_FAILED] {kind}: {reason}")


def get_domain(url):
    try:
        return urlparse(url).netloc
    except:
        return ""

def is_similar(text1, text2):
    if not text1 or not text2:
        return False
    ratio = difflib.SequenceMatcher(None, str(text1).lower(), str(text2).lower()).ratio()
    return ratio > SIMILARITY_THRESHOLD

def extract_topic_tokens(text):
    text = str(text or "")
    raw_tokens = []
    raw_tokens.extend(re.findall(r"[A-Za-z]{1,12}(?:[-/][A-Za-z0-9]{1,12})+", text))
    raw_tokens.extend(re.findall(r"[A-Za-z]{2,}\d+[A-Za-z0-9-]*", text))
    raw_tokens.extend(re.findall(r"[\u30A1-\u30FAー]{2,}", text))
    raw_tokens.extend(re.findall(r"[一-龥々]{2,8}", text))
    tokens = []
    seen = set()
    for token in raw_tokens:
        for part in re.split(r"[/／]", token):
            t = part.strip().lower()
            if not t or t in TOPIC_TOKEN_STOPWORDS:
                continue
            if len(t) <= 1:
                continue
            if t.isdigit():
                continue
            if t in seen:
                continue
            seen.add(t)
            tokens.append(t)
    return tokens

def is_same_topic_text(text1, text2):
    if not text1 or not text2:
        return False
    ratio = difflib.SequenceMatcher(None, str(text1).lower(), str(text2).lower()).ratio()
    if ratio >= SHEET2_SIMILARITY_THRESHOLD:
        return True
    tokens1 = set(extract_topic_tokens(text1))
    tokens2 = set(extract_topic_tokens(text2))
    if not tokens1 or not tokens2:
        return False
    overlap = tokens1 & tokens2
    # Exterior market coverage brings unrelated vehicles with common words such
    # as battery/launch/output into the same pool. Four shared words alone are
    # insufficient; preserve the legacy interior rule and the model-name rules
    # below, but require substantial vocabulary agreement for this broad rule.
    overlap_ratio = len(overlap) / len(tokens1 | tokens2)
    if len(overlap) >= 4 and (EDITION.id != "exterior" or overlap_ratio >= 0.5):
        return True
    model_like_overlap = [tok for tok in overlap if re.search(r"\d|[-/]", tok)]
    if len(model_like_overlap) >= 2:
        return True
    if len(overlap) >= 3 and any(re.search(r"\d|[-/]", tok) or tok.isascii() for tok in overlap):
        return True
    return False

def is_interior_related(title, content=""):
    text = (str(title) + " " + str(content)).lower()
    return any(kw.lower() in text for kw in INTERIOR_KEYWORDS)


def prefilter_results_for_enrichment(items, per_country_limit=None):
    """Limit expensive LLM processing to the strongest candidates per country."""
    if per_country_limit is None:
        try:
            default_limit = EDITION.config.get("search", {}).get("maximum_candidates_per_country", 30) if EDITION.id == "exterior" else 30
            per_country_limit = int(os.getenv("MAX_ENRICH_PER_COUNTRY", str(default_limit)))
        except Exception:
            per_country_limit = 30
    if not per_country_limit or per_country_limit <= 0:
        return items

    def score_item(item):
        title = item.get("タイトル", "")
        content = item.get("内容", "")
        rel_score, _, hits = compute_relevance(title, content)
        text = f"{title} {content}".lower()
        interior_hits = sum(1 for kw in INTERIOR_KEYWORDS_LOWER if kw and kw in text)
        source = str(item.get("ソース", ""))
        image = str(item.get("画像URL", ""))
        score = rel_score * 100.0 + min(interior_hits, 8) * 20.0 + len(hits) * 10.0
        if source and source != "GoogleNews":
            score += 25.0
        if image and not is_missing_url(image) and not is_suspicious_image_url(image):
            score += 15.0
        if len(str(content)) >= 80:
            score += 8.0
        weak_words = ["recall", "lawsuit", "stock", "sales", "工場", "販売台数", "株", "訴訟", "リコール"]
        if EDITION.id == "exterior":
            # Market and regulation signals are useful in their own editorial lane.
            weak_words = ["stock price", "株価", "celebrity", "芸能", "gaming"]
            if exterior_rules.matching_trend_topics(text):
                score += 30.0
            if exterior_scope.theme_hits(text):
                score += 60.0
        if any(w.lower() in text for w in weak_words):
            score -= 25.0
        return score

    grouped = {}
    for order, item in enumerate(items):
        item["_prefilter_order"] = order
        item["_prefilter_score"] = score_item(item)
        grouped.setdefault(item.get("国", ""), []).append(item)

    picked = []
    for group_country, group in grouped.items():
        group.sort(key=lambda x: (x.get("_prefilter_score", 0), -x.get("_prefilter_order", 0)), reverse=True)
        if EDITION.id == "exterior":
            # Reserve review capacity for trends; a product keyword count must not
            # crowd out a market report before the semantic LLM review.
            chosen = []
            review_limit = min(per_country_limit, int(EDITION.config.get("search", {}).get("maximum_paper_candidates", 20))) if exterior_papers.is_paper(group_country) else per_country_limit
            # Spend the same budget on relevant-looking recent candidates before
            # unrelated fresh feed items. Within each tier, newest still wins;
            # this is not a quota per day. Hints never establish final acceptance.
            def review_tier(item):
                hinted = (item.get("_previous_target")
                          or exterior_rules.news_category(item.get("タイトル"), item.get("内容"))[0]
                          or event_collection.review_candidates([item], 1))
                return bool(hinted), str(item.get("日付", ""))

            tiers = {id(item): review_tier(item) for item in group}
            for tier in sorted(set(tiers.values()), reverse=True):
                daily = [item for item in group if tiers[id(item)] == tier]
                required = [item for item in daily if item.get("_previous_target")]
                trends = [item for item in daily if item not in required and exterior_rules.news_category(item.get("タイトル"), item.get("内容"))[0] == "trend"]
                trend_slots = min(max(1, review_limit // 5), max(0, review_limit - len(chosen) - len(required)))
                # Give every technical family a chance before keyword-rich articles fill the review budget.
                diverse = []
                for theme in exterior_scope.THEMES:
                    candidate = next((item for item in daily if item not in required + diverse + trends and theme in exterior_scope.theme_hits(str(item.get("タイトル", "")) + " " + str(item.get("内容", "")))), None)
                    if candidate is not None:
                        diverse.append(candidate)
                event_slots_left = event_collection.REVIEW_SLOTS - len(event_collection.review_candidates(chosen))
                event_candidates = event_collection.review_candidates(daily, event_slots_left)
                ordered = list(required)
                for item in event_candidates + diverse + trends[:trend_slots]:
                    if item not in ordered:
                        ordered.append(item)
                ordered.extend(item for item in daily if item not in ordered)
                chosen.extend(ordered[:max(0, review_limit - len(chosen))])
            picked.extend(chosen)
        else:
            event_candidates = event_collection.review_candidates(group)
            ordered = event_candidates + [item for item in group if item not in event_candidates]
            picked.extend(ordered[:per_country_limit])
    picked.sort(key=lambda x: x.get("_prefilter_order", 0))
    for item in picked:
        item.pop("_prefilter_order", None)
        item.pop("_prefilter_score", None)
        item.pop("_previous_target", None)
    return picked


def parse_date(date_str):
    if not date_str:
        return None
    try:
        dt = parser.parse(str(date_str))
        if EDITION.id == "exterior" and dt.tzinfo is not None:
            dt = dt.astimezone(JST)
        return dt.strftime('%Y-%m-%d')
    except:
        return None


def search_date_clause(target_dates):
    """Search a wide enough window, then enforce exact JST dates on results."""
    if EDITION.id != "exterior" or not target_dates:
        return "when:1d"
    earliest = min(datetime.strptime(value, "%Y-%m-%d").date() for value in target_dates)
    days = max(2, (datetime.now(JST).date() - earliest).days + 2)
    return f"when:{days}d"


def edition_search_keywords(settings, limit=None):
    products = list(settings.get("keywords", []))
    if EDITION.id != "exterior":
        return products[:limit] if limit else products
    trends = list(settings.get("trend_keywords", []))
    combined = []
    for index in range(max(len(products), len(trends))):
        for group in (products, trends):
            if index < len(group) and group[index] not in combined:
                combined.append(group[index])
    return combined[:limit] if limit else combined


def google_news_keyword_limit():
    if EDITION.id == "exterior" and "GOOGLE_NEWS_KEYWORD_LIMIT" not in os.environ:
        return int(EDITION.config.get("search", {}).get("google_news_keyword_limit", GOOGLE_NEWS_KEYWORD_LIMIT))
    return GOOGLE_NEWS_KEYWORD_LIMIT


def google_news_search_keywords(country, target_dates):
    settings = COUNTRY_SETTINGS.get(country, {})
    limit = google_news_keyword_limit()
    ordinary = edition_search_keywords(settings, limit)
    if EDITION.id == "exterior" and EDITION.config.get("search", {}).get("rotate_google_news_keywords"):
        pool = edition_search_keywords(settings)
        if pool and 0 < limit < len(pool):
            # Keep every configured technical/market query in circulation while
            # matching the interior per-run budget. Anchor to the latest issue
            # day (not the clock) so retries and multi-day runs use the same set.
            day = datetime.strptime(max(target_dates), "%Y-%m-%d").date() if target_dates else datetime.now(JST).date()
            offset = (day.toordinal() * limit) % len(pool)
            ordinary = [pool[(offset + index) % len(pool)] for index in range(limit)]
    return list(dict.fromkeys(ordinary + event_collection.search_keywords(country, target_dates)))


def editorial_feedback():
    key = (EDITION.id, str(EDITION.content_dir))
    if key not in EDITORIAL_FEEDBACK_CACHE:
        snapshot = load_feedback_snapshot(EDITION)
        EDITORIAL_FEEDBACK_CACHE[key] = snapshot
        if snapshot.get("status") != "fresh":
            print(f"  [EDITORIAL_POLICY_WARNING] snapshot={snapshot.get('status')}; 組込みの選定方針を使用")
    return EDITORIAL_FEEDBACK_CACHE[key]


def summary_language_problem(country, title, body):
    return base_summary_language_problem("paper-checked" if EDITION.id == "exterior" and exterior_papers.is_paper(country) else country, title, body)


def store_exterior_assessment(item, assessment):
    if EDITION.id == "exterior":
        inferred = exterior_rules.news_category(item.get("タイトル"), item.get("内容"))
        item["記事区分"] = assessment.get("category", inferred[0])
        item["トレンド分類"] = assessment.get("trend_topic", inferred[1])
        fields = exterior_scope.review_fields(assessment, item["記事区分"])
        for key, column in (("development_lane", "外装関連区分"), ("source_evidence", "外装技術根拠"), ("application", "外装応用仮説"), ("policy_version", "外装選定基準")):
            item[column] = fields[key]
        if fields["development_lane"] == "exclude":
            item["LLM判定"] = "非対象"


def interior_evidence_source(item):
    """Keep the original article body used for assessment in the saved row."""
    content = str(item.get("内容", "") or "").strip()
    if EDITION.id != "interior" or not USE_LLM:
        return content
    url = item.get("URL", "")
    if not is_valid_article_url(url, allow_google_news=False):
        return content
    article_text = fetch_article_text(url)
    if (isinstance(article_text, str) and len(article_text) >= 150
            and len(article_text) > len(content) and not unusable_text(article_text)):
        # Summaries are generated text and must never become source evidence.
        # Persist the same raw body that the evidence validator will inspect.
        content = article_text
        item["内容"] = content
    return content


def split_exterior_reassessment(frame, target_dates):
    """Re-review requested dates without losing other dates or forcing acceptance."""
    if frame.empty:
        return frame, []
    dates = pd.to_datetime(frame.get("日付"), errors="coerce").dt.strftime("%Y-%m-%d")
    mask = dates.isin(set(target_dates))
    records = frame.loc[mask].fillna("").to_dict("records")
    for item in records:
        item["_previous_target"] = item.get("LLM判定") == "対象"
        for field in ("LLM判定", "LLM後処理", "内装関連度", "内装判定理由", "記事区分", "トレンド分類",
                      "タイトル（日本語）", "内容（日本語）"):
            item[field] = ""
    return frame.loc[~mask].copy(), records

def extract_image_from_rss(entry, base_url=""):
    """Return a usable image URL carried by an RSS/Atom entry itself."""
    from html import unescape

    candidates = []
    try:
        base_url = urljoin(base_url, str(entry.get("link") or "")) or base_url
    except ValueError:
        base_url = ""
    image_extensions = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp")
    non_image_extensions = (".mp4", ".m4v", ".mov", ".webm", ".mp3", ".m4a", ".wav", ".pdf", ".svg")

    def add(candidate):
        if not isinstance(candidate, str) or not candidate.strip():
            return
        candidate = unescape(candidate).strip()
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        try:
            candidate = urljoin(base_url, candidate)
            parsed = urlparse(candidate)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                return
            if parsed.username or parsed.password or parsed.path.lower().endswith(non_image_extensions):
                return
        except ValueError:
            return
        if not is_suspicious_image_url(candidate) and candidate not in candidates:
            candidates.append(candidate)

    def add_media(media, *, thumbnail=False):
        for item in media if isinstance(media, (list, tuple)) else []:
            if not isinstance(item, dict):
                continue
            candidate = item.get("url") or item.get("href") or ""
            mime = str(item.get("type") or "").lower().split(";", 1)[0].strip()
            medium = str(item.get("medium") or "").lower()
            # media:content may contain videos; an image thumbnail is separate.
            if (mime and not mime.startswith("image/")) or medium in ("video", "audio", "document"):
                continue
            try:
                image_extension = urlparse(str(candidate)).path.lower().endswith(image_extensions)
            except ValueError:
                continue
            if thumbnail or mime.startswith("image/") or medium == "image" or image_extension:
                add(candidate)

    add_media(entry.get("media_content", []))
    add_media(entry.get("media_thumbnail", []), thumbnail=True)
    add_media(entry.get("enclosures", []))
    links = entry.get("links", [])
    add_media([item for item in links if isinstance(item, dict) and item.get("rel") == "enclosure"]
              if isinstance(links, (list, tuple)) else [])
    item_image = entry.get("image", "")
    if isinstance(item_image, dict):
        item_image = item_image.get("href") or item_image.get("url") or ""
    add(item_image)
    # BeautifulSoup also handles uppercase tags, lazy images and HTML entities.
    content = entry.get("content", [])
    content = content if isinstance(content, (list, tuple)) else []
    fields = [entry.get("summary", ""), *[item.get("value", "") for item in content if isinstance(item, dict)]]
    for html_field in fields:
        if not isinstance(html_field, str) or not html_field:
            continue
        # PR TIMES RDF descriptions carry plain-text [画像1: URL] links. The
        # resize query may be truncated by "..."; use only the intact, explicit
        # CDN image path, never guess an image from the release/article ID.
        if (urlparse(base_url).hostname or "").lower() in ("prtimes.jp", "www.prtimes.jp"):
            for candidate in re.findall(
                r'\[画像\d*\s*[:：]\s*(https://prcdn\.freetls\.fastly\.net/release_image/[^\s?<>"\]]+\.(?:png|jpe?g|webp|gif|avif))(?=[?\s\]])',
                unescape(html_field), re.IGNORECASE,
            ):
                add(candidate)
        for img in BeautifulSoup(html_field, "html.parser").find_all("img"):
            for attr in ("srcset", "data-srcset"):
                variants = []
                remaining = str(img.get(attr) or "")
                while remaining.strip(" ,\t\r\n"):
                    remaining = remaining.lstrip(" ,\t\r\n")
                    parts = remaining.split(None, 1)
                    candidate = parts[0]
                    remaining = parts[1] if len(parts) > 1 else ""
                    descriptor = ""
                    if candidate.endswith(","):
                        candidate = candidate.rstrip(",")
                    elif remaining:
                        descriptor, separator, remaining = remaining.partition(",")
                        if not separator:
                            remaining = ""
                    size = re.fullmatch(r"(\d+(?:\.\d+)?)[wx]", descriptor.strip())
                    # Keep commas inside CDN query values (e.g. resize=1200,800).
                    variants.append((float(size.group(1)) if size else 0, candidate))
                for _, candidate in sorted(variants, key=lambda value: value[0], reverse=True):
                    add(candidate)
            for attr in ("data-src", "data-original", "src"):
                add(img.get(attr))
    candidates.sort(key=rank_image_url, reverse=True)
    return candidates[0] if candidates else ""

def strip_expiring_params(url):
    """yimg.jp のクエリパラメータをすべて除去する（exp=, pri=, w=, h= など）。
    これらのリサイズ・有効期限パラメータはバリアントによって404を引き起こすため。"""
    if not url or "yimg.jp" not in str(url).lower():
        return url
    if "?" not in url:
        return url
    try:
        from urllib.parse import urlparse, urlunparse
        p = urlparse(url)
        return urlunparse(p._replace(query=""))
    except Exception:
        return url

def extract_item_image_map_from_rss_xml(xml_bytes):
    """Extract <item><link>/<image> pairs from RSS XML (Yahoo media feeds use this pattern)."""
    mapping = {}
    try:
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item"):
            link = (item.findtext("link") or "").strip()
            image = (item.findtext("image") or "").strip()
            if link and image:
                image = strip_expiring_params(image.replace("&amp;", "&"))
                mapping[link] = image
    except Exception:
        pass
    return mapping

def is_target_date(pub_date, target_dates):
    if not target_dates:
        return True
    return pub_date in target_dates

def normalize_image_url(candidate, base_url):
    if not candidate:
        return ""
    candidate = str(candidate).strip().rstrip("\\")
    if candidate.startswith("//"):
        candidate = "https:" + candidate
    elif candidate.startswith("/"):
        candidate = urljoin(base_url, candidate)
    if candidate.startswith("http"):
        candidate = strip_expiring_params(candidate)
        return candidate
    return ""

def rank_image_url(url: str) -> int:
    """Prefer higher-quality Yahoo (yimg.jp) image variants when multiple candidates exist."""
    if not url:
        return -999
    score = 0
    lower = url.lower()
    if "yimg.jp" in lower:
        score += 10
        # Prefer URLs with explicit size/quality params
        if "pri=" in lower:
            score += 5
        if "w=" in lower or "h=" in lower:
            score += 3
        # Prefer larger image index when available (e.g. -000-3- over -000-2- over -000-1-)
        m = re.search(r"-000-(\d+)-", lower)
        if m:
            try:
                score += int(m.group(1))
            except Exception:
                pass
    if "news_bt/" in lower or "newsapp_bt/" in lower:
        score += 12
    if "autoimg.cn" in lower:
        score += 10
        if "autohomecar__" in lower:
            score += 8
    if "_200200/" in lower or "/0/0" in lower:
        score -= 8
    if is_suspicious_image_url(url):
        score -= 50
    return score


def is_suspicious_image_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return True
    lower = url.strip().lower()
    if not lower.startswith("http"):
        return True
    marker_text = lower
    try:
        parsed = urlparse(lower)
        if parsed.hostname == "imagecn.gasgoo.com" and parsed.path.startswith("/moblogo/news/ueditor/"):
            # Verified article-photo directory; "moblogo" is not a logo file.
            # The filename, query and every other placeholder marker still apply.
            marker_text = lower.replace("/moblogo/news/ueditor/", "/news/ueditor/", 1)
    except ValueError:
        return True
    if any(marker in marker_text for marker in SUSPICIOUS_IMAGE_MARKERS):
        return True
    m = re.search(r"[/_-]w(\d{1,4})h(\d{1,4})[/_-]", lower)
    if m:
        try:
            if int(m.group(1)) < 220 or int(m.group(2)) < 220:
                return True
        except Exception:
            pass
    if re.search(r"/\d+_200200/0(?:$|[?#])", lower):
        return True
    if lower.endswith(".svg"):
        return True
    return False


def is_valid_article_url(url: str, allow_google_news: bool = True) -> bool:
    """Reject malformed/truncated URLs before they reach the published data."""
    if not url or not isinstance(url, str):
        return False
    value = url.strip()
    if any(ch.isspace() for ch in value):
        return False
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    host = (parsed.hostname or "").strip(".").lower()
    if parsed.scheme not in ("http", "https") or not host or "." not in host:
        return False
    if host in {"www.g", "g"} or len(host) < 4:
        return False
    if host.endswith(("googleusercontent.com", "gstatic.com", "google-analytics.com", "googletagmanager.com")) or re.match(r"lh\d+\.google", host):
        return False
    if re.search(r"\.(?:jpe?g|png|gif|webp|svg|avif|ico|js|css|woff2?|ttf)$", parsed.path, re.IGNORECASE):
        return False
    if not allow_google_news:
        if host == "google.com" or host.endswith(".google.com") or ".google." in host:
            return False
    return True


def choose_best_yimg_variant(url: str) -> str:
    """Try sibling Yahoo image variants and pick a non-placeholder one."""
    if not url or "yimg.jp" not in str(url).lower():
        return url or ""
    # Strip all query params first so candidates are probed without resize/expiry params
    url = strip_expiring_params(url)
    m = re.search(r"(-000-)(\d+)(-)", url)
    if not m:
        return url

    prefix_a, num_s, prefix_b = m.groups()
    try:
        base_num = int(num_s)
    except Exception:
        return url

    # Probe around current number (higher first), then fallback to common indices.
    probe = []
    for n in range(max(base_num + 3, 9), 0, -1):
        probe.append(n)
    # keep order unique
    seen = set()
    ordered = []
    for n in probe:
        if n in seen:
            continue
        seen.add(n)
        ordered.append(n)

    for n in ordered:
        cand = re.sub(r"-000-\d+-", f"{prefix_a}{n}{prefix_b}", url, count=1)
        if not check_url_ok(cand, is_image=True):
            continue
        if is_yimg_placeholder(cand):
            continue
        return cand
    return url

def collect_image_candidates(soup, base_url):
    candidates = []
    metas = [
        ("property", "og:image:secure_url"),
        ("property", "og:image"),
        ("name", "og:image"),
        ("name", "twitter:image"),
        ("property", "twitter:image"),
        ("name", "twitter:image:src"),
        ("property", "twitter:image:src"),
        ("name", "citation_image"),
    ]
    for attr, val in metas:
        m = soup.find("meta", attrs={attr: val})
        if m and m.get("content"):
            candidates.append(m.get("content"))
    link_img = soup.find("link", rel="image_src")
    if link_img and link_img.get("href"):
        candidates.append(link_img.get("href"))
    img = soup.find("img", src=True)
    if img:
        candidates.append(img.get("src"))
    img_ds = soup.find("img", attrs={"data-src": True})
    if img_ds:
        candidates.append(img_ds.get("data-src"))
    img_dsset = soup.find("img", attrs={"data-srcset": True})
    if img_dsset:
        srcset = img_dsset.get("data-srcset", "")
        if srcset:
            first = srcset.split(",")[0].strip().split(" ")[0]
            candidates.append(first)
    # JSON-LD image candidates
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
        except Exception:
            continue
        def extract_from_json(obj):
            if isinstance(obj, str):
                return [obj]
            if isinstance(obj, list):
                out = []
                for v in obj:
                    out.extend(extract_from_json(v))
                return out
            if isinstance(obj, dict):
                out = []
                for key in ["image", "thumbnail", "logo"]:
                    if key in obj:
                        out.extend(extract_from_json(obj[key]))
                return out
            return []
        candidates.extend(extract_from_json(data))
    # MSN/Bing: pick direct img-s-msn URL
    text = soup.decode()
    match = re.search(r'https?://img-[\w.-]+/[^"\'\s>]+\.img[^"\'\s>]*', text)
    if match:
        candidates.append(match.group(0))
    host = urlparse(base_url).netloc.lower()
    if "qq.com" in host or "gtimg.com" in host:
        candidates.extend(re.findall(r'https?://inews\.gtimg\.com/(?:news_bt|newsapp_bt)/[^"\'\s>]+', text, flags=re.IGNORECASE))
    if "autohome.com.cn" in host or "autoimg.cn" in host:
        candidates.extend(re.findall(r'https?://(?:www\d?|car\d?|img\d?|z|car3)\.autoimg\.cn/[^"\'\s>]+(?:jpg|jpeg|png|webp)[^"\'\s>]*', text, flags=re.IGNORECASE))
    if "sina.com.cn" in host or "sinaimg.cn" in host:
        candidates.extend(re.findall(r'https?://n\.sinaimg\.cn/[^"\'\s>]+(?:jpg|jpeg|png|webp)[^"\'\s>]*', text, flags=re.IGNORECASE))
    normalized = []
    seen = set()
    for cand in candidates:
        norm = normalize_image_url(cand, base_url)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        normalized.append(norm)
    normalized = [u for u in normalized if not is_suspicious_image_url(u)]
    if normalized:
        normalized.sort(key=rank_image_url, reverse=True)
    return normalized

def is_pubmed_or_pmc_url(url):
    if not url:
        return False
    lower = url.lower()
    host = urlparse(lower).netloc
    return (
        host.endswith("pubmed.ncbi.nlm.nih.gov")
        or host.endswith("pmc.ncbi.nlm.nih.gov")
        or "/pmc/" in lower
    )

def is_pubmed_placeholder_image(url):
    if not url:
        return False
    return PUBMED_META_IMAGE in url

def extract_pmc_url_from_html(html):
    if not html:
        return ""
    patterns = [
        r"https?://pmc\.ncbi\.nlm\.nih\.gov/articles/PMC\d+/?",
        r"https?://www\.ncbi\.nlm\.nih\.gov/pmc/articles/PMC\d+/?",
    ]
    for pat in patterns:
        m = re.search(pat, html)
        if m:
            return m.group(0)
    m = re.search(r"/pmc/articles/PMC\d+/?", html)
    if m:
        return urljoin("https://www.ncbi.nlm.nih.gov", m.group(0))
    return ""

def extract_pmc_figure_image(soup, base_url):
    for img in soup.select("figure img[src], img[src]"):
        src = img.get("src")
        if not src:
            continue
        lower = src.lower()
        if any(x in lower for x in ["logo", "icon", "sprite", "blank", "spacer", "placeholder"]):
            continue
        if "pmc/articles" in lower or "/bin/" in lower or "/pmc/" in lower:
            norm = normalize_image_url(src, base_url)
            if norm:
                return norm
    return ""

def fetch_image_from_page(url, timeout=10):
    """Fetch og:image or figure image from the article page."""
    if not url:
        return ""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return ""
        html = resp.text
        soup = BeautifulSoup(html, "html.parser")
        candidates = collect_image_candidates(soup, url)
        image_url = candidates[0] if candidates else ""

        if is_pubmed_or_pmc_url(url) or is_pubmed_placeholder_image(image_url):
            pmc_url = extract_pmc_url_from_html(html)
            if pmc_url and pmc_url != url:
                pmc_img = fetch_image_from_page(pmc_url, timeout=timeout)
                if pmc_img and not is_pubmed_placeholder_image(pmc_img):
                    return pmc_img
            pmc_img_inline = extract_pmc_figure_image(soup, url)
            if pmc_img_inline:
                return pmc_img_inline

        return image_url
    except Exception:
        return ""

def fetch_meta_description(url, timeout=10):
    """Fetch og:description or meta description from the article page."""
    if not url:
        return ""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        meta = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            return meta.get("content").strip()
        return ""
    except Exception:
        return ""

def resolve_final_url(url, timeout=5):
    """リダイレクトを解決して最終URLを返す（失敗時は元URL）"""
    if not url:
        return url
    try:
        parsed = urlparse(url)
        # Google NewsのRSSリンクは ?url= や中間ページ経由なので優先的に実URLを抽出
        qs = parse_qs(parsed.query)
        if parsed.netloc.endswith("news.google.com"):
            if "url" in qs and qs["url"]:
                candidate = qs["url"][0]
                if is_valid_article_url(candidate, allow_google_news=False):
                    return candidate
            # base64相当のペイロードからURLを抽出
            try:
                payload = parsed.path.split("/")[-1].split("?")[0]
                pad = "=" * (-len(payload) % 4)
                decoded = base64.urlsafe_b64decode(payload + pad).decode("utf-8", errors="ignore")
                m = re.search(r"https?://[^\s'\"]+", decoded)
                if m and is_valid_article_url(m.group(0), allow_google_news=False):
                    return m.group(0)
            except Exception:
                pass
        resp = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        final_url = resp.url or url
        # news.google.com の記事ページから canonical を拾う
        if urlparse(final_url).netloc.endswith("news.google.com"):
            try:
                soup = BeautifulSoup(resp.text, "html.parser")
                canonical = soup.find("link", rel="canonical")
                if canonical and canonical.get("href"):
                    final_url = canonical.get("href")
                else:
                    og = soup.find("meta", property="og:url")
                    if og and og.get("content"):
                        final_url = og.get("content")
            except Exception:
                pass
        if is_valid_article_url(final_url):
            return final_url
        return url
    except Exception:
        return url

def resolve_with_playwright(url, timeout_ms=15000):
    """PlaywrightでJSレンダリング後のURLと画像を取得（Playwrightがある場合のみ）"""
    if not PLAYWRIGHT_AVAILABLE or not USE_PLAYWRIGHT:
        return None, None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="load", timeout=timeout_ms)
            original_host = (urlparse(url).hostname or "").lower()
            original_is_google_news = original_host.endswith("news.google.com")
            final_url = page.url if is_valid_article_url(page.url) else ""
            image_url = ""
            # canonical
            canonical = page.locator("link[rel=canonical]").first
            if canonical.count() > 0:
                href = canonical.get_attribute("href")
                if href and is_valid_article_url(href):
                    final_url = href
            # og:image
            og_image = page.locator("meta[property='og:image'], meta[name='og:image'], meta[name='twitter:image'], meta[property='twitter:image']").first
            if og_image.count() > 0:
                content = og_image.get_attribute("content")
                if content:
                    image_url = content
            # ページ中の外部リンクをサーチ（非google）
            if original_is_google_news and not is_valid_article_url(final_url, allow_google_news=False):
                html = page.content()
                # Only navigable links can be article candidates. Raw HTML also
                # contains image and analytics URLs, unrelated to the RSS article.
                links = [anchor.get("href", "") for anchor in BeautifulSoup(html, "html.parser").find_all("a", href=True)]
                for l in links:
                    if is_valid_article_url(l, allow_google_news=False) and "youtube" not in l.lower():
                        final_url = l
                        break
            browser.close()
            if original_is_google_news and not is_valid_article_url(final_url, allow_google_news=False):
                return None, None
            if image_url and is_suspicious_image_url(image_url):
                image_url = ""
            return final_url or None, image_url or None
    except Exception:
        return None, None

def search_hit_matches_title(title, hit_title):
    """True when a search hit's title is recognisably the same headline."""
    def norm(text):
        text = re.sub(r"\s+-\s+[^-]{1,40}$", "", str(text or ""))  # " - Publisher"
        return re.sub(r"[\W_]+", "", text).lower()

    a, b = norm(title), norm(hit_title)
    if len(a) < 8 or len(b) < 8:
        return False
    # A dictionary hit such as "technological - Linguee" is contained in a
    # longer headline but is not that article. Require comparable coverage.
    if (a in b or b in a) and min(len(a), len(b)) / max(len(a), len(b)) >= 0.7:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.6


def search_article_url(title, country=""):
    """記事タイトルでWeb検索し、最上位のURLを返す（DDGSが使える場合のみ）"""
    if not DDGS_AVAILABLE:
        return ""
    query = title
    try:
        with DDGS() as ddgs:
            results = ddgs.text(query, region=None, safesearch="off", max_results=3)
            for r in results:
                url = r.get("href") or r.get("url")
                if not url or not is_valid_article_url(url, allow_google_news=False):
                    continue
                if is_excluded_source(url, EDITION.id):
                    continue
                publisher = re.search(r"\s+-\s+([A-Za-z0-9.-]+\.[A-Za-z]{2,})$", title)
                if publisher:
                    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
                    expected = publisher.group(1).lower().removeprefix("www.")
                    if host != expected and not host.endswith("." + expected):
                        continue
                # A top hit is often a homepage or an unrelated page sharing a
                # word (e.g. "海豹" -> Wikipedia "Seal"); require the hit to be
                # the same article.
                path = urlparse(url).path.strip("/")
                if not path or re.fullmatch(r"(?:[a-z]{2}(?:[-_][a-z]{2})?)(?:\.html?)?", path, re.IGNORECASE):
                    continue
                if not search_hit_matches_title(title, r.get("title", "")):
                    continue
                return url
    except Exception:
        return ""
    return ""

def load_prompt_text():
    if not PROMPT_PATH.exists():
        return ""
    for enc in ("utf-8", "utf-8-sig", "cp932"):
        try:
            text = PROMPT_PATH.read_text(encoding=enc)
            if text and text.strip():
                return text
        except Exception:
            continue
    return ""

def image_url_to_data_url(image_url):
    """画像URLをLLM入力向けのdata URLに変換（サイズ縮小）"""
    if not image_url or not PIL_AVAILABLE:
        return ""
    if image_url in LLM_IMAGE_CACHE:
        return LLM_IMAGE_CACHE[image_url]
    try:
        resp = requests.get(image_url, headers=HEADERS, timeout=LLM_IMAGE_TIMEOUT)
        if resp.status_code >= 400:
            return ""
        clen = resp.headers.get("Content-Length")
        if clen:
            try:
                if int(clen) > LLM_IMAGE_MAX_BYTES:
                    return ""
            except Exception:
                pass
        data = resp.content
        if not data:
            return ""
        img = Image.open(BytesIO(data))
        img = img.convert("RGB")
        img.thumbnail((LLM_IMAGE_MAX_SIZE, LLM_IMAGE_MAX_SIZE), Image.LANCZOS)
        buf = BytesIO()
        fmt = (LLM_IMAGE_FORMAT or "JPEG").upper()
        img.save(buf, format=fmt, quality=80, optimize=True)
        mime = "jpeg" if fmt in ("JPG", "JPEG") else fmt.lower()
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        data_url = f"data:image/{mime};base64,{b64}"
        LLM_IMAGE_CACHE[image_url] = data_url
        return data_url
    except Exception:
        return ""

def call_llm_classify(title, content, image_url="", mode="both"):
    """ローカルLLMで対象判定と画像判定を実施する"""
    global PROMPT_TEXT, LLM_ERROR_LOGGED
    if not USE_LLM:
        return "", ""
    if not PROMPT_TEXT:
        PROMPT_TEXT = load_prompt_text()
    if not PROMPT_TEXT:
        if mode in ("both", "relevance"):
            record_exterior_llm_failure("relevance", "classification prompt unavailable")
        if not LLM_ERROR_LOGGED:
            print("  ✗ プロンプト.md を読み込めませんでした（エンコード/パス確認）")
            LLM_ERROR_LOGGED = True
        return "", ""
    content = bounded_llm_source(content)[0]
    cache_key = (EDITION.id, exterior_scope.POLICY_VERSION if EDITION.id == "exterior" else INTERIOR_VEHICLE_SCOPE_VERSION, title, content, image_url, mode)
    if cache_key in LLM_CACHE:
        cached = LLM_CACHE[cache_key]
        if EDITION.id != "exterior" or (isinstance(cached, (tuple, list)) and len(cached) == 2
                and (mode not in ("both", "relevance") or cached[0] in ("対象", "非対象"))
                and (mode not in ("both", "photo") or cached[1] in ("あり", "なし"))):
            return cached
        LLM_CACHE.pop(cache_key, None)
    if not USE_LLM:
        return "", ""
    if mode == "relevance":
        prompt = (
            f"{(exterior_scope.SCOPE_TEXT if EDITION.id == 'exterior' else '')}\n{PROMPT_TEXT}\n\nタイトル:\n{title}\n\n本文:\n{content}\n\n"
            "以下を簡潔にJSONで回答してください。\n"
            "keys=['relevance']\n"
            "relevanceは対象ならtrue/false。理由は不要。"
        )
    elif mode == "photo":
        prompt = (
            f"{(exterior_scope.SCOPE_TEXT if EDITION.id == 'exterior' else '')}\n{PROMPT_TEXT}\n\nタイトル:\n{title}\n\n本文:\n{content}\n\n"
            "以下を簡潔にJSONで回答してください。\n"
            "keys=['has_target_photo']\n"
            f"has_target_photoは「{PHOTO_TARGET_LABEL}」の写真が本文や画像から確認できそうならtrue/false。理由は不要。"
        )
    else:
        prompt = (
            f"{(exterior_scope.SCOPE_TEXT if EDITION.id == 'exterior' else '')}\n{PROMPT_TEXT}\n\nタイトル:\n{title}\n\n本文:\n{content}\n\n"
            "以下を簡潔にJSONで回答してください。\n"
            "keys=['relevance','has_target_photo']\n"
            "relevanceは対象ならtrue/false。\n"
            f"has_target_photoは「{PHOTO_TARGET_LABEL}」の写真が本文や画像から確認できそうならtrue/false。理由は不要。"
        )
    try:
        content_payload = prompt
        if mode != "relevance" and LLM_IMAGE_INPUT and isinstance(image_url, str) and image_url.startswith("http"):
            data_url = image_url_to_data_url(image_url)
            if data_url:
                content_payload = [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]
        payload = {
            "model": LLM_MODEL,
            "reasoning_effort": LLM_REASONING_EFFORT,
            "messages": [
                {"role": "user", "content": content_payload},
                {"role": "assistant", "content": "<think>\n</think>\n"},
            ],
            "temperature": 0.2,
        }
        resp = _post_llm(json=payload, timeout=LLM_TIMEOUT)
        if resp.status_code != 200:
            if isinstance(content_payload, list):
                payload["messages"][0]["content"] = prompt
                resp = _post_llm(json=payload, timeout=LLM_TIMEOUT)
            if resp.status_code != 200:
                if mode in ("both", "relevance"):
                    record_exterior_llm_failure("relevance", f"HTTP {resp.status_code}")
                if not LLM_ERROR_LOGGED:
                    print(f"  ✗ LLM呼び出しエラー: HTTP {resp.status_code}")
                    print(resp.text[:200])
                    LLM_ERROR_LOGGED = True
                return "", ""
        txt = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
        rel = ""
        photo = ""
        try:
            if mode in ("both", "relevance"):
                m = re.search(r'"relevance"\s*:\s*(true|false)', txt, re.IGNORECASE)
                if m:
                    rel = "対象" if m.group(1).lower() == "true" else "非対象"
            if mode in ("both", "photo"):
                m2 = re.search(r'"has_target_photo"\s*:\s*(true|false)', txt, re.IGNORECASE)
                if m2:
                    photo = "あり" if m2.group(1).lower() == "true" else "なし"
        except Exception:
            pass
        if mode in ("both", "relevance") and not rel:
            record_exterior_llm_failure("relevance", "response has no valid relevance boolean")
        result = (rel, photo)
        if EDITION.id != "exterior" or ((mode not in ("both", "relevance") or rel)
                and (mode not in ("both", "photo") or photo)):
            LLM_CACHE[cache_key] = result
        return result
    except Exception as e:
        if mode in ("both", "relevance"):
            record_exterior_llm_failure("relevance", type(e).__name__)
        if not LLM_ERROR_LOGGED:
            print(f"  LLM error: {e}")
            LLM_ERROR_LOGGED = True
        return "", ""

def extract_json_object(text):
    if not text:
        return {}
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(cleaned[start:end + 1])
        except Exception:
            return {}
    return {}

def normalize_interior_score(value):
    try:
        score = float(value)
    except Exception:
        m = re.search(r"-?\d+(?:\.\d+)?", str(value or ""))
        if not m:
            return None
        score = float(m.group(0))
    if score <= 1:
        score *= 100
    return int(max(0, min(100, round(score))))

def spread_interior_score(score, title="", url="", image_interior=None):
    score = normalize_interior_score(score)
    if score is None:
        return None
    if image_interior is True:
        score = max(score + 8, 62)
    elif image_interior is False:
        score = max(score - 2, 0)
    key = f"{title}|{url}|{image_interior}"
    digest = hashlib.md5(key.encode("utf-8", errors="ignore")).digest()[0]
    offset = (digest % 7) - 3
    if 3 < score < 97:
        score += offset
    return int(max(0, min(100, score)))


def _contains_any(text, words):
    return any(word in text for word in words)


def non_passenger_vehicle_cap(text):
    """Return a conservative relevance cap for vehicles outside passenger cars."""
    text = str(text or "").lower()
    motorcycle_terms = [
        "\u30d0\u30a4\u30af", "\u30aa\u30fc\u30c8\u30d0\u30a4", "\u4e8c\u8f2a\u8eca", "\u30b9\u30af\u30fc\u30bf\u30fc",
        "motorcycle", "motorbike", "two-wheeler", "two wheeler",
    ]
    bus_terms = [
        "\u8def\u7dda\u30d0\u30b9", "\u89b3\u5149\u30d0\u30b9", "\u9ad8\u901f\u30d0\u30b9", "\u30b9\u30af\u30fc\u30eb\u30d0\u30b9",
        "\u5927\u578b\u30d0\u30b9", "\u4e2d\u578b\u30d0\u30b9", "\u5c0f\u578b\u30d0\u30b9",
    ]
    if _contains_any(text, motorcycle_terms) or re.search(r"\b(?:motorcycles?|motorbikes?|scooters?)\b", text):
        return "motorcycle", 18
    if _contains_any(text, bus_terms) or re.search(r"\b(?:buses|bus|coaches|coach)\b", text):
        return "bus", 28
    if "\u30d0\u30b9" in text and "\u30d0\u30b9\u30b1\u30c3\u30c8" not in text:
        return "bus", 28
    if ("\u30c8\u30e9\u30c3\u30af" in text and "\u30b5\u30a6\u30f3\u30c9\u30c8\u30e9\u30c3\u30af" not in text) or re.search(r"\b(?:trucks?|lorries|lorry)\b", text):
        return "truck", 35
    return "", None


def calibrate_interior_score(score, title="", content="", summary="", image_interior=None):
    """Tune LLM score toward usefulness for interior product planning."""
    score = normalize_interior_score(score)
    if score is None:
        return None, ""
    if EDITION.id == "exterior":
        return exterior_rules.calibrate_score(score, title, content, summary)
    text = f"{title} {content} {summary}".lower()

    product_terms = [
        "interior", "cabin", "cockpit", "seat cover", "center console", "cup holder",
        "dashboard", "instrument panel", "infotainment", "display", "hmi", "hud",
        "trim", "ambient lighting", "upholstery", "material",
        "内装", "車内", "室内", "キャビン", "インテリア", "シートカバー",
        "ドリンクホルダー", "ティシューケース", "etcカバー", "コンソール",
        "ダッシュボード", "インパネ", "ディスプレイ", "スクリーン", "hud",
        "hmi", "加飾", "トリム", "素材", "質感", "快適",
    ]
    accessory_terms = [
        "accessory", "accessories", "純正", "専用グッズ", "専用設計",
        "ドリンクホルダー", "ティシューケース", "etcカバー", "シートカバー",
    ]
    flagship_terms = [
        "sクラス", "s-class", "mercedes-benz s", "flagship", "フラッグシップ",
        "luxury sedan", "高級セダン", "ラグジュアリー",
    ]
    refresh_terms = [
        "大刷新", "刷新", "改良", "一部改良", "facelift", "refresh", "updated",
        "初公開", "revealed", "unveiled",
    ]
    defect_terms = [
        "recall", "リコール", "defect", "fault", "不具合", "crash test",
        "衝突試験", "修理部品", "未完了", "failure",
    ]

    reason = ""
    has_product = _contains_any(text, product_terms)
    has_accessory = _contains_any(text, accessory_terms)
    has_flagship_refresh = _contains_any(text, flagship_terms) and _contains_any(text, refresh_terms)
    has_defect = _contains_any(text, defect_terms)

    if has_accessory:
        score = max(score, 90)
        reason = "interior accessory/product"
    if has_flagship_refresh and (has_product or image_interior is True):
        score = max(score, 82)
        reason = "flagship interior refresh"
    if has_product and image_interior is True and not has_defect:
        score = max(score, 78)
    if has_defect:
        # Defect/recall stories can be directly related to seats or IPs, but they
        # are usually less useful than product, material, HMI, or design news.
        score = min(score, 68)
        reason = "defect/recall cap"

    vehicle_class, vehicle_cap = non_passenger_vehicle_cap(text)
    if vehicle_cap is not None and score > vehicle_cap:
        score = vehicle_cap
        reason = f"non-passenger vehicle cap: {vehicle_class}"

    return int(max(0, min(100, score))), reason

def call_llm_interior_assessment(title, content, image_url="", url="", summary=""):
    """Local LLM judgment for fuzzy interior relevance, including image evidence."""
    global LLM_ERROR_LOGGED
    if not USE_LLM:
        return None
    content = bounded_llm_source(content)[0]
    cache_key = (EDITION.id, exterior_scope.POLICY_VERSION if EDITION.id == "exterior" else INTERIOR_VEHICLE_SCOPE_VERSION, "product_assessment", title, content, image_url, url, summary)
    if cache_key in LLM_CACHE:
        cached = LLM_CACHE[cache_key]
        if EDITION.id != "exterior" or (isinstance(cached, dict) and isinstance(cached.get("score"), int)
                                        and 0 <= cached["score"] <= 100):
            return cached
        LLM_CACHE.pop(cache_key, None)
    prompt = (
        "Classify this automotive news item for usefulness to vehicle interior product planning.\n"
        "Continue from the provided JSON prefix. Use real values, for example: 87,\"reason\":\"seat and display plus cabin image\",\"image_interior\":true}\n"
        "score is an exact integer 0-100. image_interior is true, false, or null.\n"
        "Avoid coarse buckets and avoid ending most scores in 0 or 5. Use the whole 0-100 range.\n\n"
        "Scoring method:\n"
        "Start with product-planning relevance: 0-75 based on how useful the item is for interior parts, materials, HMI, seat, console, trim, comfort, or cabin UX planning.\n"
        "Add image evidence: +8 to +15 if the image clearly shows useful cabin/interior details; +3 to +7 if partly useful; +0 if exterior/logo/unclear/no image.\n"
        "Then adjust 0-10 points for specificity: concrete product details, dimensions, materials, suppliers, UI functions, or user experience deserve more.\n\n"
        "Text relevance guide:\n"
        "70-75: article is mainly interior accessory, material, seat cover, cockpit, dashboard, HMI, display, center console, trim, ambient lighting, audio, comfort equipment, cabin UX, or a flagship cabin/interior refresh.\n"
        "50-69: vehicle news/review where concrete interior features are important, or a seat/interior safety issue with limited product-design learning.\n"
        "30-49: interior/HMI/cabin is present but secondary.\n"
        "15-29: weak or indirect interior relevance.\n"
        "0-14: battery, sales volume, production, factory, partnership, policy, exterior-only, price-only, charging, drivetrain, or company news with almost no cabin detail.\n\n"
        "Strict rules:\n"
        "No concrete cabin/interior/HMI/display/seat/material/audio/comfort detail in text and no interior image => score 35 or lower.\n"
        "Interior accessories, seat covers, console/cup-holder products, trim/material changes, and flagship cabin refreshes should generally score higher than defect/recall-only stories.\n"
        "Seat or dashboard recall/defect stories are relevant but usually cap around 55-68 unless the article explains reusable design, material, or UX lessons.\n"
        "Battery deployment/share/capacity => 0-18 unless cabin products or a clear cabin image are present.\n"
        "Sales/factory/partnership/pricing campaign => 0-28 unless interior features are central.\n"
        "ADAS/LiDAR general is not interior unless in-cabin HMI/driver monitoring/display is central.\n"
        "Buses/coaches are outside the passenger-car interior scope and must score 28 or lower.\n"
        "Motorcycles/motorbikes/scooters are outside the cabin scope and must score 18 or lower.\n"
        "A motorcycle TFT meter, seat, switchgear, storage or comfort feature is not a passenger-car cabin feature. Do not infer a car application.\n"
        "Trucks/lorries are secondary to passenger-car interior planning and must score 35 or lower.\n"
        "If two items have similar text relevance, rank the one with a clear interior image higher.\n"
        "Use semantic judgment, not keyword matching.\n"
        f"Title: {title}\n"
        f"Article/snippet: {content}\n"
        f"Japanese summary if available: {summary}\n"
        f"URL: {url}\n"
    )
    if EDITION.id == "exterior":
        prompt = exterior_rules.assessment_prompt(title, content, url, summary)
    content_payload = prompt
    used_image = False
    if LLM_IMAGE_INPUT and isinstance(image_url, str) and image_url.startswith("http"):
        data_url = image_url_to_data_url(image_url)
        if data_url:
            used_image = True
            content_payload = [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
    payload = {
        "model": LLM_MODEL,
        "reasoning_effort": LLM_REASONING_EFFORT,
        "messages": [
            {"role": "user", "content": content_payload},
            {"role": "assistant", "content": "{\"score\":"},
        ],
        "temperature": 0.1,
    }
    try:
        resp = _post_llm(json=payload, timeout=LLM_TIMEOUT)
        if resp.status_code != 200 and used_image:
            payload["messages"][0]["content"] = prompt
            resp = _post_llm(json=payload, timeout=LLM_TIMEOUT)
        if resp.status_code != 200:
            record_exterior_llm_failure("score", f"HTTP {resp.status_code}")
            if not LLM_ERROR_LOGGED:
                print(f"  LLM interior assessment error: HTTP {resp.status_code}")
                print(resp.text[:200])
                LLM_ERROR_LOGGED = True
            return None
        response_payload = resp.json()
        txt = response_payload.get("choices", [{}])[0].get("message", {}).get("content", "")
        data = extract_json_object(txt)
        if not data:
            # Some local models continue the assistant's {"score": prefix.
            # Recover the whole object so category fields survive alongside score.
            data = extract_json_object('{"score":' + txt)
        score = normalize_interior_score(data.get("score", data.get("interior_score")))
        if score is None:
            m = re.search(r'"(?:score|interior_score)"\s*:\s*([0-9.]+)', txt)
            score = normalize_interior_score(m.group(1)) if m else None
        if score is None:
            m = re.search(r'^\s*([0-9.]+)\s*,\s*"reason"\s*:', txt)
            score = normalize_interior_score(m.group(1)) if m else None
        if score is None:
            m = re.search(r'^\s*"?\s*([0-9.]+)\s*"?,\s*"?reason"?\s*:', txt)
            score = normalize_interior_score(m.group(1)) if m else None
        if score is None:
            record_exterior_llm_failure("score", "response has no valid product score")
            return None
        image_interior = data.get("image_interior")
        if isinstance(image_interior, str):
            lowered = image_interior.strip().lower()
            if lowered in ("true", "yes", "1", "あり", "内装"):
                image_interior = True
            elif lowered in ("false", "no", "0", "なし", "外装"):
                image_interior = False
            else:
                image_interior = None
        elif not isinstance(image_interior, bool):
            image_interior = None
        if EDITION.id == "exterior" and not used_image:
            image_interior = None  # No visual verdict without image evidence.
        raw_score = score
        raw_reason = normalize_text(str(data.get("reason", "") or ""))
        reason = raw_reason[:80]
        if not reason:
            m = re.search(r'"reason"\s*:\s*"([^"]*)"', txt)
            if m:
                reason = normalize_text(m.group(1))[:80]
        if image_interior is None and (EDITION.id != "exterior" or used_image):
            m = re.search(r'"image_interior"\s*:\s*(true|false|null)', txt, re.IGNORECASE)
            if m:
                raw = m.group(1).lower()
                image_interior = True if raw == "true" else (False if raw == "false" else None)
        if EDITION.id == "interior":
            score = spread_interior_score(score, title, url, image_interior)
        category, trend_topic = "", ""
        if EDITION.id == "exterior":
            category, trend_topic = exterior_rules.news_category(title, content, data.get("category"), data.get("trend_topic"))
            score, calibration_reason = exterior_rules.calibrate_score(score, title, content, summary,
                                                                       data.get("category"), data.get("trend_topic"))
        else:
            score, calibration_reason = calibrate_interior_score(score, title, content, summary, image_interior)
        if calibration_reason:
            reason = (reason + "; " + calibration_reason).strip("; ")[:80]
        result = {"score": score, "image_interior": image_interior, "reason": reason}
        if EDITION.id == "exterior":
            if not data.get("development_lane") and category == "product" and exterior_scope.transfer_candidate(f"{title} {content}") and not exterior_rules.AUTOMOTIVE_CONTEXT.search(f"{title} {content}"):
                data["development_lane"] = "transfer"
            result.update(category=category, trend_topic=trend_topic, **exterior_scope.review_fields(data, category))
            if result["development_lane"] == "exclude":
                result.update(score=min(score, 35), category="", trend_topic="")
        LLM_CACHE[cache_key] = result
        return result
    except Exception as e:
        record_exterior_llm_failure("score", type(e).__name__)
        if not LLM_ERROR_LOGGED:
            print(f"  LLM interior assessment error: {e}")
            LLM_ERROR_LOGGED = True
        return None

def check_url_ok(url, is_image=False, timeout=URL_CHECK_TIMEOUT):
    """URLが有効ならTrue、無効ならFalse"""
    if not url or not isinstance(url, str):
        return False
    lower = url.lower()
    is_yimg = "yimg.jp" in lower
    if "favicon" in lower or "sprite" in lower:
        return False
    if is_image and (is_suspicious_image_url(url) or "googleusercontent" in lower):
        return False
    try:
        resp = requests.head(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        if resp.status_code >= 400:
            if is_image and is_yimg:
                try:
                    get_resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
                    if get_resp.status_code >= 400:
                        return False
                    ctype = get_resp.headers.get("Content-Type", "").lower()
                    return "image" in ctype
                except Exception:
                    return False
            return False
        ctype = resp.headers.get("Content-Type", "").lower()
        clen = resp.headers.get("Content-Length")
        if is_image:
            if "image" not in ctype:
                if is_yimg:
                    try:
                        get_resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
                        if get_resp.status_code >= 400:
                            return False
                        ctype = get_resp.headers.get("Content-Type", "").lower()
                        if "image" not in ctype:
                            return False
                    except Exception:
                        return False
                else:
                    return False
            try:
                if clen and int(clen) < 1500:
                    return False
            except Exception:
                pass
        return True
    except Exception:
        if is_image and is_yimg:
            try:
                get_resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
                if get_resp.status_code >= 400:
                    return False
                ctype = get_resp.headers.get("Content-Type", "").lower()
                return "image" in ctype
            except Exception:
                return False
        return False

def bulk_fetch_images(urls):
    """URLリストを並列取得して画像URLを返す辞書を作成"""
    unique = []
    seen = set()
    for u in urls:
        if not u or u in seen:
            continue
        unique.append(u)
        seen.add(u)
    results = {u: "" for u in unique}
    if not unique:
        return results
    with ThreadPoolExecutor(max_workers=IMAGE_FETCH_WORKERS) as executor:
        future_to_url = {executor.submit(fetch_image_from_page, u): u for u in unique}
        for fut in as_completed(future_to_url):
            u = future_to_url[fut]
            try:
                results[u] = fut.result()
            except Exception:
                results[u] = ""
    # 二次: 失敗分を長めタイムアウトで再取得
    secondary_targets = [u for u, img in results.items() if is_missing_url(img)]
    if secondary_targets:
        with ThreadPoolExecutor(max_workers=max(4, IMAGE_FETCH_WORKERS // 2)) as executor:
            future_to_url = {executor.submit(fetch_image_from_page, u, IMAGE_FETCH_TIMEOUT_SECOND): u for u in secondary_targets}
            for fut in as_completed(future_to_url):
                u = future_to_url[fut]
                try:
                    img = fut.result()
                    if img:
                        results[u] = img
                except Exception:
                    pass
    # 三次: サイトスクリーンショットサービスでサムネ生成
    # 無効ならスキップ（空欄のまま残す）
    return results

def is_missing_url(val):
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    if isinstance(val, str):
        s = val.strip()
        if s == "":
            return True
        lower = s.lower()
        # IT之家で頻出する極小プレースホルダー画像
        if "img.ithome.com/images/v2/t.png" in lower:
            return True
        if "google.com/s2/favicons" in lower:
            return True
        if lower.endswith("favicon.ico"):
            return True
        if PUBMED_META_IMAGE in lower:
            return True
        if is_suspicious_image_url(s):
            return True
    return False

def is_yimg_placeholder(url, timeout=5):
    """Detect Yahoo yimg.jp placeholder (often 404 image/gif small file)."""
    if not url or "yimg.jp" not in str(url).lower():
        return False
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
        if resp.status_code >= 400:
            return True
        ctype = (resp.headers.get("Content-Type", "") or "").lower()
        clen = resp.headers.get("Content-Length")
        if clen:
            try:
                if int(clen) < 2000:
                    return True
            except Exception:
                pass
        if "image/gif" in ctype:
            # Yahoo 404 placeholder tends to be a tiny gif
            chunk = resp.raw.read(2048, decode_content=True)
            if chunk and len(chunk) < 2000:
                return True
        return False
    except Exception:
        return True

_translation_cache = {}
_summary_cache = {}
_article_text_cache = {}

def compute_relevance(title, content=""):
    """タイトル/本文から対象分野の関連度をスコアリングする"""
    text = (str(title) + " " + str(content)).lower()
    hits = []
    seen_canon = []
    for kw in INTERIOR_KEYWORDS_LOWER:
        if kw and kw in text:
            # 同義語グループをまとめてカウント
            canon = kw
            for group in SYNONYM_GROUPS:
                if kw in group:
                    canon = sorted(group)[0]
                    break
            if canon not in seen_canon:
                seen_canon.append(canon)
            hits.append(kw)
    unique_hits = seen_canon
    score = min(1.0, len(unique_hits) / 5.0)  # 5種以上で1.0
    if score >= 0.7:
        label = "高"
    elif score >= 0.4:
        label = "中"
    else:
        label = "低"
    return round(score, 2), label, unique_hits

def normalize_text(text):
    from dailynews.prose import normalize_prose_whitespace
    return normalize_prose_whitespace(text)


def normalize_japanese_spacing(text):
    s = normalize_text(text)
    japanese = r"\u3040-\u30ff\u3400-\u9fff"
    s = re.sub(rf"(?<=[{japanese}])\s+(?=[A-Za-z0-9])", "", s)
    s = re.sub(rf"(?<=[A-Za-z0-9])\s+(?=[{japanese}])", "", s)
    return s


def normalize_known_brand_names(text):
    """機械翻訳で起きやすい自動車ブランド名の誤訳だけを補正する。"""
    s = str(text or "")
    replacements = {
        "レノワール・トゥインゴ": "ルノー・トゥインゴ",
        "マツダ・スズキ": "マルチ・スズキ",
        "日産と本田": "日産とホンダ",
        "現代の 2 つのモデル": "ヒョンデの2モデル",
        "現代の2つのモデル": "ヒョンデの2モデル",
    }
    for wrong, correct in replacements.items():
        s = s.replace(wrong, correct)
    return s


def has_japanese_kana(text):
    return re.search(r"[ぁ-ゟァ-ヿ]", str(text or "")) is not None

def has_kanji(text):
    return re.search(r"[\u4e00-\u9fff]", str(text or "")) is not None

def is_chinese_text(text):
    """CJK文字はあるが日本語仮名がない → 中国語テキストと判定"""
    s = str(text or "")
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3400-\u4dbf]", s))
    kana = len(re.findall(r"[ぁ-ゟァ-ヿ]", s))
    return cjk >= 3 and kana == 0

def kana_kanji_counts(text):
    s = str(text or "")
    kana = len(re.findall(r"[ぁ-ゟァ-ヿ]", s))
    kanji = len(re.findall(r"[\u4e00-\u9fff]", s))
    return kana, kanji

def is_kana_heavy(text, ratio=0.65, min_kana=8, kana_over_kanji=1.5):
    kana, kanji = kana_kanji_counts(text)
    total = kana + kanji
    if total == 0 or kana < min_kana:
        return False
    if kanji == 0:
        return True
    if (kana / max(kanji, 1)) >= kana_over_kanji:
        return True
    return (kana / total) >= ratio

def contains_yen(text):
    s = str(text or "")
    tokens = ["\u5186", "\u4e07\u5186", "\u5186\u53f0", "\uffe5", "JPY", "\u00a5"]
    return any(tok in s for tok in tokens)

def extract_cjk_keywords(text, limit=8):
    s = str(text or "")
    tokens = re.findall(r"[\u4e00-\u9fff]{2,}", s)
    if not tokens:
        return []
    counts = Counter(tokens)
    return [t for t, _ in counts.most_common(limit)]

def extract_latin_source_anchors(text, limit=8):
    """Extract brand/model identifiers that should survive an English-source summary."""
    from summary_grounding import BRAND_ALIASES

    generic = {
        "about", "ahead", "all", "and", "appeared", "article", "auto", "automotive",
        "car", "cars", "china", "content", "first", "five", "interior", "launch",
        "model", "news", "post", "revealed", "reveals", "seat", "seater", "the",
        "this", "version", "vehicle", "with", "from", "will", "new", "suv", "ev",
        "bev", "phev", "ice", "ai", "adas",
        "what", "why", "how", "can", "cannot", "copy", "could", "should", "would",
        "tips", "happy", "ownership", "electric", "veteran", "buy", "avoid", "your",
        "next", "almost", "anything", "have", "been", "that", "more", "than",
        "india", "europe", "screen", "problem", "budget", "goes", "back", "basics",
        "spotted", "rival", "price", "prices", "list", "out", "variants", "lakh",
        "read", "photo", "setup", "battery", "range", "charging", "features",
        "january", "february", "march", "april", "may", "june", "july", "august",
        "september", "october", "november", "december",
    }
    if EDITION.id == "exterior":
        generic.update({"laser", "steel", "polymer", "joining", "thermal", "coating", "printing",
                        "cooling", "noise", "vibration", "film", "plating", "paint", "research", "study",
                        "evaluation", "mechanical", "voltage", "current", "effect", "effects", "development", "additive"})
    tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9.+-]{1,}\b", str(text or ""))
    counts = Counter(token.casefold() for token in tokens)
    originals = {}
    for token in tokens:
        originals.setdefault(token.casefold(), token)

    anchors = []
    for key, count in counts.most_common():
        token = originals[key]
        if key in generic:
            continue
        is_acronym = token.isupper() and 2 <= len(token) <= 12
        is_model_code = any(ch.isdigit() for ch in token)
        is_repeated_name = count >= 2 and len(token) >= 4 and token[0].isupper()
        if is_acronym or is_model_code or is_repeated_name or key in BRAND_ALIASES:
            anchors.append(token)
        if len(anchors) >= limit:
            break
    return anchors

def summary_matches_source(summary, source, title=""):
    """要約がソース（タイトル+本文）と内容的に一致するか確認。
    漢字語句とカタカナ固有名詞（3字以上）の両方でチェック。
    """
    check_text = (title + " " + source).strip() if title else source
    kanji_keys = extract_cjk_keywords(check_text)
    kata_keys = re.findall(r'[\u30a1-\u30f6\u30fc]{3,}', check_text)
    latin_keys = extract_latin_source_anchors(check_text)
    all_keys = list(set(kanji_keys + kata_keys + latin_keys))
    if not all_keys:
        return True
    from summary_grounding import source_identifiers_match

    folded_summary = str(summary or "").casefold()
    return any(k.casefold() in folded_summary for k in kanji_keys + kata_keys) or source_identifiers_match(summary, latin_keys)

def enforce_kanji_text(text):
    if not text or not USE_LLM:
        return ""
    prompt = (
        "Rewrite the following Japanese into natural Japanese with kanji.\n"
        "Avoid kana-only output and avoid phonetic kana spellings for proper nouns.\n"
        'Output JSON only: {"text":"..."}\n\n'
        f"{text}"
    )
    output = call_llm_text(prompt)
    fixed = parse_json_field(output, "text")
    if not fixed:
        fixed = normalize_text(output)
    if fixed and has_kanji(fixed):
        return fixed
    return ""

def _is_valid_japanese(text):
    """日本語として有効か判定（仮名があり、かつ中国語テキストでない）"""
    return has_japanese_kana(text) and not is_chinese_text(text)

def ensure_japanese(text, fallback="", force=False, require_kanji=False):
    if not text:
        return ""
    if not force and _is_valid_japanese(text):
        return text
    translated = translate_text(text, target_lang="ja", force_japanese=True, require_kanji=require_kanji)
    if translated:
        needs_kanji = require_kanji and (not has_kanji(translated) or is_kana_heavy(translated))
        if needs_kanji:
            converted = enforce_kanji_text(translated)
            if converted:
                translated = converted
            else:
                translated = ""
        if translated and _is_valid_japanese(translated):
            return translated
    if fallback and fallback != text:
        translated_alt = translate_text(fallback, target_lang="ja", force_japanese=True, require_kanji=require_kanji)
        if translated_alt:
            needs_kanji = require_kanji and (not has_kanji(translated_alt) or is_kana_heavy(translated_alt))
            if needs_kanji:
                converted = enforce_kanji_text(translated_alt)
                if converted:
                    translated_alt = converted
                else:
                    translated_alt = ""
            if translated_alt and _is_valid_japanese(translated_alt):
                return translated_alt
    return translated or text

def ends_with_sentence(text):
    s = normalize_text(text)
    if not s:
        return False
    last = s[-1]
    if last in "。！？.!?":
        return True
    if last in "」』）】］" and len(s) >= 2 and s[-2] in "。！？.!?":
        return True
    return False

def trim_to_sentence(text, limit):
    s = normalize_text(text)
    if len(s) <= limit:
        return s
    best = ""
    closing_chars = "」』）】］\"'"
    for idx, char in enumerate(s[:limit]):
        if char in "。！？!?":
            best = s[: idx + 1].strip()
            continue
        if char != ".":
            continue
        prev_char = s[idx - 1] if idx > 0 else ""
        next_char = s[idx + 1] if idx + 1 < len(s) else ""
        # Decimal points such as 46.3 and 7.5 are not sentence boundaries.
        if prev_char.isdigit() and next_char.isdigit():
            continue
        if next_char and not (next_char.isspace() or next_char in closing_chars):
            continue
        best = s[: idx + 1].strip()
    if best:
        return best
    return s[:limit].strip()


def trim_title_safely(text, limit):
    s = normalize_text(text)
    if len(s) <= limit:
        return s
    sentence = trim_to_sentence(s, limit)
    if (
        len(sentence) < len(s)
        and len(sentence) >= max(15, limit // 2)
        and sentence.endswith(("。", "！", "？", "!", "?"))
    ):
        return sentence.rstrip("。")
    # A slightly long complete headline is safer than slicing a date or model name.
    # LLM compaction, not character slicing, enforces the preferred title length.
    return s


def has_suspicious_truncation(text):
    s = normalize_text(text)
    if not s:
        return True
    if re.search(r"\d\.$", s):
        return True
    return s.endswith(("、", ",", "：", ":", "／", "/", "・"))


def title_looks_incomplete(text):
    s = normalize_text(text)
    if has_suspicious_truncation(s):
        return True
    if re.search(r"\d{1,2}月\d{1,2}$", s):
        return True
    if s.endswith(("には", "では", "とは", "から", "より", "および", "及び", "の", "と", "や", "を", "が", "は", "に", "へ", "で")):
        return True
    if re.search(r"[ぁ-ん][ァ-ヶー]$", s):
        return True
    if re.search(r"(?:搭載|採用|刷新|実現|公開|廃止)し[ぁ-んァ-ヶーA-Za-z]?$", s):
        return True
    return bool(re.search(r"(?:と|や|および|及び)\s*[A-Za-z0-9][A-Za-z0-9 .+/_-]*$", s))


def call_llm_text(prompt, *, system_prompt=None):
    from summary_grounding import summary_grounding_rules

    payload = {
        "model": LLM_MODEL,
        "reasoning_effort": LLM_REASONING_EFFORT,
        "messages": [
            {"role": "system", "content": system_prompt or summary_grounding_rules()},
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": "<think>\n</think>\n"},
        ],
        "temperature": 0.2,
    }
    try:
        resp = _post_llm(json=payload, timeout=LLM_TIMEOUT)
        if resp.status_code != 200:
            return ""
        return resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception:
        return ""


def compact_title_with_llm(source_title, source_content, current_title):
    focus = "Focus on the subject and one most important automotive-interior feature. "
    if EDITION.id == "exterior":
        focus = (
            "Focus on the source's main exterior-product fact or vehicle design, market, "
            "regulation, materials or competitor trend. Preserve that subject and do not "
            "invent component details for trend articles. "
        )
    for attempt in range(2):
        prompt = (
            "Create exactly one complete, natural Japanese news headline for the source below.\n"
            f"Hard requirements: Japanese only, target 30 to {SUMMARY_TITLE_TARGET} Japanese characters, "
            f"never exceed {SUMMARY_COMPACT_TITLE_LIMIT} characters, no JSON, no quotes, no period, "
            "no explanation, and no polite desu/masu ending. Keep decimal numbers intact.\n"
            f"{focus}"
            "Highlight one source-supported change or distinguishing feature in a complete headline. "
            "Use a natural word order; do not force every headline to end with the same announcement verb. "
            "Never end with a dangling conjunction or particle.\n\n"
            f"Source title: {source_title}\n"
            f"Source content: {source_content}\n"
            f"Current Japanese title: {current_title}\n"
            f"Retry number: {attempt + 1}\n"
        )
        output = call_llm_text(prompt).strip()
        candidate = parse_json_field(output, "title")
        if not candidate:
            candidate = re.sub(r"^```(?:json|text)?\s*", "", output, flags=re.IGNORECASE)
            candidate = re.sub(r"\s*```$", "", candidate).strip()
            candidate = candidate.splitlines()[0].strip() if candidate else ""
            candidate = normalize_text(candidate.strip("\"'「」"))
        if (
            candidate
            and len(candidate) <= SUMMARY_COMPACT_TITLE_LIMIT
            and _is_valid_japanese(candidate)
            and not title_looks_incomplete(candidate)
        ):
            return candidate.rstrip("。")
    return ""


def compact_summary_with_llm(source_title, source_content, current_summary):
    from summary_grounding import summary_omits_interior_details
    from dailynews.editions import get_edition

    best_candidate = ""
    for attempt in range(2):
        prompt = (
            "Create exactly one natural Japanese automotive news summary for the source below.\n"
            "Prefer two complete sentences with natural, varied lengths; one to three sentences are allowed. "
            f"Aim for 100 to 140 characters in total and never exceed {SUMMARY_CONTENT_LIMIT} characters.\n"
            "Output Japanese summary text only: no JSON, no quotes, no heading, no explanation. "
            "Use a concise neutral news style and end every sentence with a Japanese full stop. "
            "Keep decimal numbers intact.\n"
            f"Focus on automotive {get_edition().id} facts and retain two or three concrete features. Do not invent facts.\n\n"
            f"Source title: {source_title}\n"
            f"Source content: {source_content}\n"
            f"Current Japanese summary: {current_summary}\n"
            f"Retry number: {attempt + 1}\n"
        )
        output = call_llm_text(prompt).strip()
        candidate = parse_json_field(output, "summary")
        if not candidate:
            candidate = re.sub(r"^```(?:json|text)?\s*", "", output, flags=re.IGNORECASE)
            candidate = re.sub(r"\s*```$", "", candidate).strip()
            candidate = normalize_text(candidate.strip("\"'「」"))
        if len(candidate) > SUMMARY_CONTENT_LIMIT:
            candidate = trim_to_sentence(candidate, SUMMARY_CONTENT_LIMIT)
        if candidate and not ends_with_sentence(candidate) and len(candidate) < SUMMARY_CONTENT_LIMIT:
            candidate += "。"
        if (
            candidate
            and len(candidate) <= SUMMARY_CONTENT_LIMIT
            and _is_valid_japanese(candidate)
            and ends_with_sentence(candidate)
            and not has_suspicious_truncation(candidate)
            and not summary_omits_interior_details(candidate, source_content)
        ):
            if len(candidate) > len(best_candidate):
                best_candidate = candidate
            if len(candidate) >= 80 and candidate.count("。") >= 2:
                return candidate
    return best_candidate


def parse_json_field(text, key):
    try:
        data = json.loads(text)
        return normalize_text(data.get(key, ""))
    except Exception:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*"(.*?)"', text)
        if m:
            return normalize_text(m.group(1))
    return ""

def translate_text(text, target_lang="ja", force_japanese=False, require_kanji=False):
    """翻訳（ローカルLLM）。失敗時は空文字を返す"""
    if not text:
        return ""
    key = (text, target_lang, force_japanese, require_kanji)
    if key in _translation_cache:
        return _translation_cache[key]
    if not USE_LLM:
        return ""
    if target_lang == "ja" and force_japanese:
        prompt = (
            "次の文章を自然な日本語に翻訳してください。必ず日本語で、漢字とひらがなを適切に混ぜてください。"
            "ひらがな/カタカナだけの出力は禁止です。"
            '出力はJSONのみ。形式: {"translation":"..."}\\n\\n'
            f"{text}"
        )
    else:
        prompt = (
            f"次の文章を{target_lang}に翻訳してください。出力はJSONのみ。"
            f'形式: {{"translation":"..."}}\\n\\n{text}'
        )
    if target_lang == "ja" and force_japanese:
        # 再定義: 固有名詞の当て字を抑制
        prompt = (
            "次の文章を自然な日本語に翻訳してください。必ず日本語で、漢字とひらがなを適切に混ぜてください。\n"
            "固有名詞は英字または一般的な表記を使い、ひらがな主体の当て字は避けてください。\n"
            "ひらがな/カタカナだけの出力は禁止です。\n"
            '出力はJSONのみ。形式: {"translation":"..."}\n\n'
            f"{text}"
        )
    output = call_llm_text(prompt)
    translated = parse_json_field(output, "translation")
    if target_lang == "ja" and force_japanese and require_kanji and translated and not has_kanji(translated):
        strict_prompt = (
            "次の文章を日本語に翻訳してください。必ず漢字を含め、自然な日本語にしてください。"
            "ひらがな/カタカナだけの出力は禁止です。"
            '出力はJSONのみ。形式: {"translation":"..."}\\n\\n'
            f"{text}"
        )
        # 再定義: 固有名詞の当て字を抑制
        strict_prompt = (
            "次の文章を日本語に翻訳してください。必ず漢字を含め、自然な日本語にしてください。\n"
            "固有名詞は英字または一般的な表記を使い、ひらがな主体の当て字は避けてください。\n"
            "ひらがな/カタカナだけの出力は禁止です。\n"
            '出力はJSONのみ。形式: {"translation":"..."}\n\n'
            f"{text}"
        )
        strict_prompt = strict_prompt + "\nCurrency rule: Keep original currency/units; do not convert to JPY or invent amounts."
        strict_output = call_llm_text(strict_prompt)
        strict_translated = parse_json_field(strict_output, "translation")
        if strict_translated:
            translated = strict_translated
    if target_lang == "ja" and not force_japanese and translated and not has_japanese_kana(translated):
        strict_prompt = (
            "次の文章を日本語に翻訳してください。必ず日本語で、漢字とひらがなを適切に混ぜてください。"
            "ひらがな/カタカナだけの出力は禁止です。"
            '出力はJSONのみ。形式: {"translation":"..."}\\n\\n'
            f"{text}"
        )
        strict_output = call_llm_text(strict_prompt)
        strict_translated = parse_json_field(strict_output, "translation")
        if strict_translated:
            translated = strict_translated
    if translated:
        _translation_cache[key] = translated
    return translated


def build_source_faithful_japanese_summary(title, content, html_text=""):
    """英語原文へ戻さず、原文の事実だけを使った日本語要約へ復旧する。"""
    from summary_grounding import summary_grounding_rules, summary_omits_interior_details, source_identifiers_match

    source_title = normalize_text(title)
    source_content, article_excerpt = bounded_llm_source(normalize_text(content), normalize_text(html_text))
    anchors = extract_latin_source_anchors(f"{source_title} {source_content}", limit=5)
    required = ", ".join(anchors) if anchors else "なし"

    for attempt in range(3):
        prompt = (
            "次の記事を、原文に書かれている事実だけを使って自然な日本語にしてください。\n"
            "推測、一般論、外部知識、原文にない企業名・製品名・数値を追加してはいけません。\n"
            "英語の文をそのまま残さず、固有名詞と型式のみ英字表記を許可します。\n"
            "ブランド名は日本で一般的な表記を使い、逐語訳しないでください。\n"
            f"{summary_grounding_rules()}\n"
            f"titleは{SUMMARY_TITLE_LIMIT}字以内の見出しで、途中で切らないでください。\n"
            f"summaryは{SUMMARY_CONTENT_LIMIT}字以内の常体で、必ず句点で終えてください。\n"
            "指定識別子がある場合は、そのうち少なくとも1つを原文の綴り、または一般的な日本語ブランド名で残してください。\n"
            "JSON以外は出力しないでください。形式: {\"title\":\"...\",\"summary\":\"...\"}\n\n"
            f"原文タイトル: {source_title}\n"
            f"原文内容: {source_content}\n"
            f"本文抜粋: {article_excerpt}\n"
            f"指定識別子: {required}\n"
            f"再試行回数: {attempt + 1}"
        )
        output = call_llm_text(prompt)
        candidate_title = normalize_text(parse_json_field(output, "title"))
        candidate_body = normalize_text(parse_json_field(output, "summary"))
        if not (_is_valid_japanese(candidate_title) and _is_valid_japanese(candidate_body)):
            print(f"  [SUMMARY_REPAIR_RETRY] attempt={attempt + 1} reason=invalid_japanese")
            continue
        if anchors and not source_identifiers_match(f"{candidate_title} {candidate_body}", anchors):
            print(f"  [SUMMARY_REPAIR_RETRY] attempt={attempt + 1} reason=source_identifier_mismatch")
            continue
        candidate_title = trim_title_safely(candidate_title, SUMMARY_TITLE_LIMIT)
        candidate_body = trim_to_sentence(candidate_body, SUMMARY_CONTENT_LIMIT)
        if title_looks_incomplete(candidate_title) or summary_omits_interior_details(
            candidate_body, f"{source_content} {article_excerpt}"
        ):
            print(f"  [SUMMARY_REPAIR_RETRY] attempt={attempt + 1} reason=incomplete_title_or_missing_interior")
            continue
        if candidate_body and not ends_with_sentence(candidate_body):
            candidate_body += "。"
        return candidate_title, candidate_body

    # JSON要約に失敗した場合も、原文を個別翻訳して英語へは戻さない。
    translated_title = translate_text(
        source_title, target_lang="ja", force_japanese=True, require_kanji=True
    )
    translated_body = translate_text(
        source_content, target_lang="ja", force_japanese=True, require_kanji=True
    )
    if _is_valid_japanese(translated_title) and _is_valid_japanese(translated_body):
        translated_title = trim_title_safely(translated_title, SUMMARY_TITLE_LIMIT)
        translated_body = trim_to_sentence(translated_body, SUMMARY_CONTENT_LIMIT)
        if title_looks_incomplete(translated_title) or summary_omits_interior_details(
            translated_body, f"{source_content} {article_excerpt}"
        ):
            return "", ""
        if translated_body and not ends_with_sentence(translated_body):
            translated_body += "。"
        return translated_title, translated_body
    return "", ""

def fetch_article_text(url):
    if not url or not isinstance(url, str) or not url.startswith("http"):
        return ""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    # Gasgoo omits an HTTP charset; requests.text otherwise corrupts its UTF-8.
    strict_source = EDITION.id == "exterior" or host == "auto.gasgoo.com"
    cache_key = (ARTICLE_TEXT_VERSION, url) if strict_source else url
    if cache_key in _article_text_cache:
        cached_text = _article_text_cache[cache_key]
        if not strict_source or not unusable_text(cached_text):
            return trim_article_noise(cached_text, url)
        _article_text_cache.pop(cache_key, None)
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            print(f"  [FETCH_FAIL] HTTP {resp.status_code}: {url}")
            return ""
        html = decode_html(resp.content, resp.headers.get("Content-Type", "")) if strict_source else resp.text
    except Exception as e:
        print(f"  [FETCH_FAIL] {type(e).__name__}: {url}")
        return ""
    soup = BeautifulSoup(html, "html.parser")
    if strict_source and is_error_page(soup):
        print(f"  [FETCH_BLOCKED] Access/error page is not article evidence: {url}")
        return ""
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if strict_source:
        for tag in soup.select("nav, [role='navigation']"):
            tag.decompose()
    if host == "auto.gasgoo.com":
        main = soup.select_one("#ArticleContent")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif EDITION.id == "exterior" and host in ("cnbeta.com.tw", "cnbeta.com"):
        main = soup.select_one(".cnbeta-article-body") or soup.select_one("#artibody")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif host in ("automotiveinteriorsworld.com", "automotivetestingtechnologyinternational.com"):
        # This site's navigation contains <article> cards before the actual story.
        main = soup.select_one("article.type-post .entry-content") or soup.select_one("article.type-post")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif host in ("autodesignmagazine.com", "plasticsengineering.org"):
        main = soup.select_one("article .post-content") or soup.select_one(".post-content")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif host == "autocar.co.uk":
        main = soup.select_one(".field-name-body")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif host == "thetruthaboutcars.com":
        # The surrounding <main> also includes unrelated headlines and comments.
        main = soup.select_one(".js-activity-body")
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    elif host in ("motor1.com", "indiacarnews.com"):
        selector = "article .postBody" if host == "motor1.com" else ".tdb_single_content .tdb-block-inner"
        main = soup.select_one(selector)
        if main is None:
            print(f"  [FETCH_SHORT] Article body not found: {url}")
            return ""
    else:
        main = soup.find("article") or soup.find("main") or soup.body or soup
    text = " ".join(main.stripped_strings)
    text = normalize_text(text)
    text = trim_article_noise(text, url)
    if strict_source and unusable_text(text):
        print(f"  [FETCH_BLOCKED] Unusable article text: {url}")
        return ""
    if len(text) > SUMMARY_HTML_CHARS:
        text = text[:SUMMARY_HTML_CHARS]
    char_count = len(text)
    if char_count < 100:
        print(f"  [FETCH_SHORT] {char_count}chars: {url}")
    else:
        print(f"  [FETCH_OK] {char_count}chars: {url}")
    _article_text_cache[cache_key] = text
    return text

def copilot_summary_usable(headline, body, country, source_title, source):
    from currency_guard import CurrencyUnitError, repair_indian_price_units
    from summary_grounding import reverses_equipment_criticism

    if (len(headline) > SUMMARY_TITLE_LIMIT or len(body) > SUMMARY_CONTENT_LIMIT
            or headline.endswith("。") or not body.endswith("。")
            or not _is_valid_japanese(body) or summary_language_problem(country, headline, body)):
        return False
    combined = f"{headline}。{body}"
    if (not summary_matches_source(combined, source, title=source_title)
            or reverses_equipment_criticism(combined, source)):
        return False
    try:
        repair_indian_price_units(headline, source, country)
        repair_indian_price_units(body, source, country)
    except CurrencyUnitError:
        return False
    return True


def summarize_article(title, content, url, country=""):
    """URL本文 + 既存タイトル/本文から日本語要約を生成"""
    from currency_guard import CURRENCY_RULES, CurrencyUnitError, repair_indian_price_units

    cache_key = (url or "", title or "", content or "")
    if cache_key in _summary_cache:
        return _summary_cache[cache_key]
    if not USE_LLM:
        fallback_title = normalize_text(title)
        fallback_body = normalize_text(content)
        fallback_title = trim_title_safely(fallback_title, SUMMARY_TITLE_LIMIT)
        fallback_body = trim_to_sentence(fallback_body, SUMMARY_CONTENT_LIMIT)
        if fallback_body and not ends_with_sentence(fallback_body):
            fallback_body = fallback_body + "。"
        _summary_cache[cache_key] = (fallback_title, fallback_body)
        return fallback_title, fallback_body

    html_text = ""
    is_exterior_paper = EDITION.id == "exterior" and exterior_papers.is_paper(country)
    if isinstance(url, str) and url and not is_exterior_paper:
        if "gasgoo.com" not in url:
            html_text = fetch_article_text(url)
    # Prompts get a bounded copy; grounding checks below use the full text.
    full_content, full_html = content, html_text
    content, html_text = bounded_llm_source(content, html_text)
    source_text = f"{title} {content}"
    cn_keywords = extract_cjk_keywords(source_text) if country == "中国" else []
    keep_terms = ""
    if cn_keywords:
        keep_terms = "Use these terms as-is (do not translate): " + ", ".join(cn_keywords[:6]) + "\\n"
    currency_rule = CURRENCY_RULES
    prompt = (
        "以下の情報を統合して、日本語で要約してください。\\n"
        f"条件1: タイトルは{SUMMARY_TITLE_TARGET}字程度、最大{SUMMARY_TITLE_LIMIT}字の自然なニュース見出し。です・ます調や句点を避け、途中で切らない。\\n"
        f"条件2: 内容は{SUMMARY_CONTENT_LIMIT}字以内の自然な常体（だ・である調）。文を途中で切らない。\\n"
        "条件3: 事実ベースで簡潔に。\\n"
        "条件4: 可能なら固有名詞/数値/企業名など本文の具体情報を1つ以上含める。\\n"
        "条件5: 内容は必ず句点で終える。\\n"
        "条件6: 自動車内装・シート・インテリア（素材/HMI/コックピット/加飾/快適装備）に関連する情報を中心に要約すること。該当情報がない場合は記事全体を要約する。\\n"
        "条件7: 出力はJSONのみ。形式: {\"title\":\"...\",\"summary\":\"...\"}\\n\\n"
    )
    if country == "中国":
        prompt = (
            "以下の情報を統合して、日本語で要約してください。\n"
            "IMPORTANT: Output must be entirely in Japanese. Do NOT output Chinese characters as the main language. "
            "All text in title and summary must be Japanese (kanji+kana mix).\n"
            f"条件1: タイトルは{SUMMARY_TITLE_TARGET}字程度、最大{SUMMARY_TITLE_LIMIT}字の自然なニュース見出し。です・ます調や句点を避け、途中で切らない。\n"
            f"条件2: 内容は{SUMMARY_CONTENT_LIMIT}字以内の自然な常体（だ・である調）。文を途中で切らない。\n"
            "条件3: 事実ベースで簡潔に。\n"
            "条件4: 可能なら固有名詞/数値/企業名など具体情報を2つ以上含める。\n"
            "条件5: 内容は必ず句点で終える。\n"
            "条件6: 自動車内装・シート・インテリア（素材/HMI/コックピット/加飾/快適装備）に関連する情報を中心に要約すること。該当情報がない場合は記事全体を要約する。\n"
            "条件7: 漢字や一般的なカタカナ表記を優先し、ひらがな主体の当て字は使わない。\n"
            "条件8: 固有名詞は英字表記か一般的な日本語表記（例: Huawei=ファーウェイ、Dongfeng=東風）を使う。不明な場合はカタカナ読みに変換する。\n"
            "条件9: 出力はJSONのみ。形式: {\"title\":\"...\",\"summary\":\"...\"}\n\n"
        )
    if EDITION.id == "exterior":
        prompt = prompt.replace("自動車内装・シート・インテリア（素材/HMI/コックピット/加飾/快適装備）に関連する情報を中心に要約すること。該当情報がない場合は記事全体を要約する。", exterior_rules.SUMMARY_FOCUS)
    instructions = prompt.replace("\\n", "\n")
    separator = "\n" if country == "中国" else "\\n"
    prompt += separator.join((f"既存タイトル: {title}", f"既存内容: {content}",
                              f"本文HTML抽出: {html_text}", f"URL: {url}"))
    extra_rules = []
    if is_exterior_paper:
        extra_rules.append("論文の要旨だけに基づく要約。研究の方法・結果と限界を区別し、本文を読んだように書かず、要旨にない実験条件や外装への採用実績を補わない。")
    if keep_terms:
        extra_rules.append(keep_terms)
    prompt += "\n" + "\n".join([*extra_rules, currency_rule])
    pair = None
    if os.environ.get("DAILYNEWS_SUMMARY_PROVIDER") == "copilot":
        from dailynews.article_summaries import build_prompt, try_summary
        from summary_grounding import summary_grounding_rules

        editor_rules = "\n".join([instructions, *extra_rules, summary_grounding_rules()])
        source = f"{title} {full_content} {full_html}"
        pair = try_summary(build_prompt(editor_rules, title, content, html_text),
                           lambda h, b: copilot_summary_usable(h, b, country, title, source))
    if pair:
        summary_title, summary_body = pair
    else:
        output = call_llm_text(prompt)
        summary_title = parse_json_field(output, "title")
        summary_body = parse_json_field(output, "summary")

    if len(summary_title) > SUMMARY_TITLE_LIMIT or len(summary_body) > SUMMARY_CONTENT_LIMIT or not ends_with_sentence(summary_body):
        refine_prompt = (
            f"次のJSONのtitleとsummaryを条件内に収めて書き直してください。\\n"
            "条件0: 必ず日本語で出力する（中国語・英語・その他言語は禁止）。\\n"
            f"条件1: タイトルは{SUMMARY_TITLE_TARGET}字程度、最大{SUMMARY_TITLE_LIMIT}字のニュース見出し。です・ます調や句点を避け、途中で切らない。\\n"
            f"条件2: 内容は{SUMMARY_CONTENT_LIMIT}字以内の常体（だ・である調）。文を途中で切らない。\\n"
            "条件3: 内容は必ず句点で終える。\\n"
            "出力はJSONのみ。\\n\\n"
            f'{{"title":"{summary_title}","summary":"{summary_body}"}}'
        )
        refined = call_llm_text(refine_prompt)
        summary_title = parse_json_field(refined, "title") or summary_title
        summary_body = parse_json_field(refined, "summary") or summary_body

    if not summary_title:
        summary_title = translate_text(title) or normalize_text(title)
    if not summary_body:
        summary_body = translate_text(content) or normalize_text(content)

    force_jp = (country == "中国")
    summary_title = ensure_japanese(summary_title, title, force=force_jp, require_kanji=force_jp)
    summary_body = ensure_japanese(summary_body, content, force=force_jp, require_kanji=force_jp)

    # Retry if summary looks off-topic (全国対応)
    source_text = f"{title} {content}"
    combined = f"{summary_title} {summary_body}"
    if not summary_matches_source(combined, source_text, title=title):
        print(f"  [SUMMARY_MISMATCH] タイトル不一致のためリトライ: {title[:50]}")
        if country == "中国":
            keywords = ", ".join(extract_cjk_keywords(source_text))
            identifiers = ", ".join(extract_latin_source_anchors(source_text))
            retry_prompt = (
                "Summarize strictly based on the provided title/content. Avoid generic AI boilerplate.\n"
                f"Title limit: {SUMMARY_TITLE_LIMIT} chars. Summary limit: {SUMMARY_CONTENT_LIMIT} chars.\n"
                "Retain at least one required brand/model identifier exactly when provided.\n"
                "Output JSON only: {\"title\":\"...\",\"summary\":\"...\"}\n\n"
                f"Title: {title}\n"
                f"Content: {content}\n"
                f"Keywords: {keywords}\n"
                f"Required identifiers: {identifiers}\n"
                f"Article text: {html_text}\n"
            )
        else:
            retry_prompt = (
                "以下の記事タイトル・本文・本文HTML抽出に基づき、正確に日本語で要約してください。汎用的なAIボイラープレートは禁止。\n"
                f"タイトルは{SUMMARY_TITLE_LIMIT}字以内、内容は{SUMMARY_CONTENT_LIMIT}字以内。内容は句点で終える。\n"
                "出力はJSONのみ。形式: {\"title\":\"...\",\"summary\":\"...\"}\n\n"
                f"記事タイトル: {title}\n"
                f"記事内容: {content}\n"
                f"本文HTML抽出: {html_text}\n"
            )
        retry = call_llm_text(retry_prompt)
        retry_title = parse_json_field(retry, "title")
        retry_body = parse_json_field(retry, "summary")
        if retry_title:
            summary_title = ensure_japanese(retry_title, title, force=force_jp, require_kanji=force_jp)
        if retry_body:
            summary_body = ensure_japanese(retry_body, content, force=force_jp, require_kanji=force_jp)

    # Avoid adding Japanese company suffixes if not present in source
    if country == "中国" and "株式会社" in f"{summary_title} {summary_body}" and "株式会社" not in source_text:
        fix_prompt = (
            "Fix this Japanese summary to avoid Japanese company suffixes like '株式会社'.\n"
            "Keep original Chinese company names as-is if unsure.\n"
            'Output JSON only: {"title":"...","summary":"..."}\n\n'
            f"Source: {source_text}\n"
            f"Title: {summary_title}\n"
            f"Summary: {summary_body}\n"
        )
        fixed = call_llm_text(fix_prompt)
        fixed_title = parse_json_field(fixed, "title")
        fixed_body = parse_json_field(fixed, "summary")
        if fixed_title:
            summary_title = ensure_japanese(fixed_title, title, force=force_jp, require_kanji=force_jp)
        if fixed_body:
            summary_body = ensure_japanese(fixed_body, content, force=force_jp, require_kanji=force_jp)

    source_text = f"{title} {content} {html_text}"
    if not contains_yen(source_text) and (contains_yen(summary_title) or contains_yen(summary_body)):
        fix_prompt = (
            "Fix currency/amounts in this Japanese summary.\n"
            "Rules: Keep original currency and units as in source; do NOT convert to JPY; do NOT invent amounts.\n"
            "If currency is unknown, remove the amount.\n"
            'Output JSON only: {"title":"...","summary":"..."}\n\n'
            f"Source: {source_text}\n"
            f"Summary title: {summary_title}\n"
            f"Summary body: {summary_body}\n"
        )
        fixed = call_llm_text(fix_prompt)
        fixed_title = parse_json_field(fixed, "title")
        fixed_body = parse_json_field(fixed, "summary")
        if fixed_title:
            summary_title = fixed_title
        if fixed_body:
            summary_body = fixed_body

    needs_final_repair = (
        len(summary_title) > SUMMARY_TITLE_LIMIT
        or len(summary_body) > SUMMARY_CONTENT_LIMIT
        or has_suspicious_truncation(summary_title)
        or has_suspicious_truncation(summary_body)
    )
    if needs_final_repair:
        print(
            "  [SUMMARY_FINAL_REPAIR] "
            f"title_len={len(summary_title)} body_len={len(summary_body)}: {title[:50]}"
        )

    if (
        len(summary_title) > SUMMARY_COMPACT_TITLE_LIMIT
        or title_looks_incomplete(summary_title)
    ):
        compact_title = compact_title_with_llm(title, f"{content} {html_text}", summary_title)
        if compact_title:
            summary_title = compact_title

    from summary_grounding import summary_omits_interior_details

    missing_interior = summary_omits_interior_details(summary_body, source_text)
    if len(summary_body) > SUMMARY_CONTENT_LIMIT or has_suspicious_truncation(summary_body) or missing_interior:
        compact_body = compact_summary_with_llm(title, f"{content} {html_text}", summary_body)
        if compact_body:
            summary_body = compact_body
        elif missing_interior:
            print(f"  [SUMMARY_{EDITION.id.upper()}_REPAIR_FAILED] {SUBJECT_NAME}の具体情報を補う再要約に失敗: {title[:50]}")

    if len(summary_title) > SUMMARY_TITLE_LIMIT:
        summary_title = trim_title_safely(summary_title, SUMMARY_TITLE_LIMIT)
    if len(summary_body) > SUMMARY_CONTENT_LIMIT:
        shortened = trim_to_sentence(summary_body, SUMMARY_CONTENT_LIMIT)
        # Keep the complete summary if a length-only cut would discard interior facts.
        if not summary_omits_interior_details(shortened, source_text):
            summary_body = shortened
    if has_suspicious_truncation(summary_title):
        summary_title = summary_title.rstrip(".,、,：:／/・ ").strip()
    if has_suspicious_truncation(summary_body):
        summary_body = summary_body.rstrip(".,、,：:／/・ ").strip()
    if summary_body and not ends_with_sentence(summary_body):
        if len(summary_body) < SUMMARY_CONTENT_LIMIT:
            summary_body = summary_body + "。"

    # --- 最終中国語チェック: 中国語が残っていたら強制翻訳リトライ (最大3回) ---
    if country == "中国":
        for attempt in range(3):
            title_cn = is_chinese_text(summary_title)
            body_cn = is_chinese_text(summary_body)
            if not title_cn and not body_cn:
                break
            print(f"  [CHINESE_DETECTED] attempt={attempt+1} title_cn={title_cn} body_cn={body_cn}: {(summary_title or summary_body)[:40]}")
            cn_force_prompt = (
                "以下の中国語テキストを日本語に翻訳してください。\n"
                "IMPORTANT: Output must be in Japanese only. Do NOT output Chinese.\n"
                f"条件1: titleは{SUMMARY_TITLE_LIMIT}字以内、句点または体言止めで終える。\n"
                f"条件2: summaryは{SUMMARY_CONTENT_LIMIT}字以内、句点で終える。\n"
                "出力はJSONのみ。形式: {\"title\":\"...\",\"summary\":\"...\"}\n\n"
                f"title: {summary_title}\n"
                f"summary: {summary_body}"
            )
            forced = call_llm_text(cn_force_prompt)
            forced_title = parse_json_field(forced, "title")
            forced_body = parse_json_field(forced, "summary")
            if forced_title and _is_valid_japanese(forced_title):
                summary_title = forced_title
            if forced_body and _is_valid_japanese(forced_body):
                summary_body = forced_body
        # 3回試みても中国語が残った場合はログに記録
        if is_chinese_text(summary_title) or is_chinese_text(summary_body):
            print(f"  [CHINESE_PERSIST] 翻訳失敗、中国語のまま残存: {(summary_title or summary_body)[:40]}")

    summary_title = normalize_japanese_spacing(summary_title)
    summary_body = normalize_japanese_spacing(summary_body)
    final_source_text = f"{title} {full_content} {full_html}"
    from summary_grounding import reverses_equipment_criticism

    if not summary_matches_source(
        f"{summary_title} {summary_body}", final_source_text, title=title
    ):
        print(f"  [SUMMARY_REJECTED] 元記事と一致しないため厳密な日本語要約へ復旧: {title[:50]}")
        repaired_title, repaired_body = build_source_faithful_japanese_summary(
            title, content, html_text
        )
        if repaired_title and repaired_body:
            summary_title = repaired_title
            summary_body = repaired_body
        else:
            # LLMが完全に利用不能な場合だけ原文を保持し、次回の復旧対象に残す。
            print(f"  [SUMMARY_REPAIR_FAILED] 日本語化失敗、次回復旧対象として保持: {title[:50]}")
            summary_title = trim_title_safely(normalize_text(title), SUMMARY_TITLE_LIMIT)
            summary_body = trim_to_sentence(normalize_text(content), SUMMARY_CONTENT_LIMIT)
            if summary_body and not ends_with_sentence(summary_body):
                summary_body += "."
    if reverses_equipment_criticism(f"{summary_title}。{summary_body}", final_source_text):
        print(f"  [SUMMARY_POLARITY_REJECTED] 装備への批評が肯定へ反転: {title[:50]}")
        repaired_title, repaired_body = build_source_faithful_japanese_summary(title, content, html_text)
        if repaired_title and repaired_body and not reverses_equipment_criticism(
            f"{repaired_title}。{repaired_body}", final_source_text
        ):
            summary_title, summary_body = repaired_title, repaired_body
        else:
            # Keep grounded source text when a rewrite still reverses the criticism.
            summary_title = trim_title_safely(normalize_text(title), SUMMARY_TITLE_LIMIT)
            summary_body = trim_to_sentence(normalize_text(content), SUMMARY_CONTENT_LIMIT)
    summary_title = normalize_known_brand_names(summary_title)
    summary_body = normalize_known_brand_names(summary_body)
    # Run after every LLM rewrite so later compaction cannot drop the scale again.
    try:
        summary_title, title_prices = repair_indian_price_units(summary_title, final_source_text, country)
        summary_body, body_prices = repair_indian_price_units(summary_body, final_source_text, country)
    except CurrencyUnitError as exc:
        # One mistranslated price must not abort the whole collection; leave
        # the article unsummarised so it is quarantined rather than published.
        print(f"  [CURRENCY_UNIT_REJECTED] {exc}: {url}")
        return "", ""
    for before, after in title_prices + body_prices:
        print(f"  [CURRENCY_UNIT_FIXED] {before} -> {after}: {url}")
    if _is_valid_japanese(summary_title) and _is_valid_japanese(summary_body):
        _summary_cache[cache_key] = (summary_title, summary_body)
    else:
        print(f"  [SUMMARY_LANGUAGE_FAILED] 日本語化未完了（再試行用に原文を保持）: {title[:50]}")
    return summary_title, summary_body

def save_with_hyperlinks(df, filename):
    drop_cols = [c for c in DROP_OUTPUT_COLUMNS if c in df.columns]
    if drop_cols:
        df = df.drop(columns=drop_cols)
    """DataFrameをCSV/Excelに保存する。Excelの場合はURL列をハイパーリンク化する"""
    if str(filename).lower().endswith(".csv"):
        csv_df = df.copy()
        for col in csv_df.columns:
            if csv_df[col].dtype == object:
                csv_df[col] = csv_df[col].astype(str).str.replace("\r\n", " ", regex=False)
                csv_df[col] = csv_df[col].str.replace("\n", " ", regex=False)
                csv_df[col] = csv_df[col].str.replace("\r", " ", regex=False)
        csv_df.to_csv(filename, index=False, quoting=csv.QUOTE_ALL, encoding="utf-8", lineterminator="\n")
        return

    df.to_excel(filename, index=False)

    wb = load_workbook(filename)
    ws = wb.active

    def apply_hyperlink(column_name):
        col_idx = None
        for col in range(1, ws.max_column + 1):
            if ws.cell(row=1, column=col).value == column_name:
                col_idx = col
                break
        if not col_idx:
            return
        for row in range(2, ws.max_row + 1):
            cell = ws.cell(row=row, column=col_idx)
            url = cell.value
            if url and isinstance(url, str) and url.startswith("http"):
                cell.hyperlink = url
                cell.style = "Hyperlink"

    apply_hyperlink("URL")
    apply_hyperlink("画像URL")

    wb.save(filename)

def load_existing_data(path):
    if not path or not os.path.exists(path):
        return pd.DataFrame()
    try:
        if str(path).lower().endswith(".csv"):
            return pd.read_csv(path, encoding="utf-8", keep_default_na=False)
        return pd.read_excel(path)
    except Exception:
        return pd.DataFrame()

def collector_article(row):
    """Adapt CSV rows to the shared, source-aware duplicate comparison."""
    def text(key):
        value = row.get(key, "")
        return "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value).strip()

    related = row.get("関連URL", [])
    if isinstance(related, str):
        try:
            related = json.loads(related) if related.strip() else []
        except (ValueError, TypeError):
            related = []
    if not isinstance(related, list):
        related = []
    return {"country": text("国"), "date": text("日付"),
            "url": normalize_article_url(text("URL")),
            "title": text("タイトル（日本語）") or text("タイトル"),
            "desc": text("内容（日本語）") or text("内容"),
            "originalTitle": text("タイトル"), "originalDesc": text("内容"),
            "evidence": extract_evidence(row), "reason": text("内装判定理由"),
            "relatedUrls": [normalize_article_url(url) for url in related if isinstance(url, str) and url.strip()]}


def collection_history_articles(rows, limit=500):
    """The checkpoint is newest-first: its tail is not recent title history."""
    ordered = sorted(rows, key=lambda row: str(row.get("日付", "")), reverse=True)
    titles = recent_title_history(ordered, limit=limit)
    wanted = set(titles)
    by_title = {}
    for row in ordered:
        title = str(row.get("タイトル", "")).strip()
        if title in wanted and title not in by_title:
            by_title[title] = collector_article(row)
        if len(by_title) == len(wanted):
            break
    return [by_title[title] for title in titles if title in by_title]


def deduplicate_fetched_articles(items, existing_rows):
    """Normalize source URLs early; compare recent stories without token overlap."""
    existing_rows = list(existing_rows)
    seen_urls = {normalize_article_url(row.get("URL", "")) for row in existing_rows}
    recent = collection_history_articles(existing_rows)
    kept, decisions = [], []
    for original in items:
        item = dict(original)
        item["URL"] = normalize_article_url(item.get("URL", ""))
        article = collector_article(item)
        if not article["url"] or not article["originalTitle"]:
            continue
        reason, representative = "", None
        if article["url"] in seen_urls:
            reason = "normalized_url"
        else:
            for previous in recent:
                reason = same_story(article, previous)
                if reason:
                    representative = previous
                    break
        if reason:
            decisions.append({"url": article["url"],
                              "duplicate_of": representative["url"] if representative else article["url"],
                              "reason": reason, "source": item.get("ソース", "不明")})
            # Keep additional source links when the representative is in this batch.
            for previous in kept:
                if previous["URL"] == decisions[-1]["duplicate_of"]:
                    links = collector_article(previous)["relatedUrls"]
                    links.extend([article["url"], *article["relatedUrls"]])
                    previous["関連URL"] = json.dumps(list(dict.fromkeys(url for url in links if url != previous["URL"])), ensure_ascii=False)
                    break
            continue
        seen_urls.add(article["url"])
        recent.append(article)
        kept.append(item)
    return kept, decisions


def sheet2_candidate_sort_score(row, title_col, title_jp_col, content_col, content_jp_col, url_col, interior_col, related_col):
    """Score fallback candidates so quota backfill stays automotive/interior-first."""
    def numeric(value):
        try:
            if value is None or str(value).strip() == "":
                return None
            val = float(value)
            if math.isnan(val):
                return None
            return val
        except Exception:
            return None

    interior_score = numeric(row.get(interior_col, ""))
    related_score = numeric(row.get(related_col, ""))
    score = 0.0
    if interior_score is not None:
        score += interior_score * 10.0
    if related_score is not None:
        score += related_score * 100.0

    text = " ".join(
        str(row.get(col, "") or "") for col in (title_jp_col, title_col, content_jp_col, content_col, url_col)
    ).lower()
    interior_hits = sum(1 for term in SHEET2_INTERIOR_TERMS if term.lower() in text)
    auto_hits = sum(1 for term in SHEET2_AUTO_TERMS if term.lower() in text)
    low_value_hits = sum(1 for term in SHEET2_LOW_VALUE_TERMS if term.lower() in text)
    score += min(interior_hits, 8) * 18.0
    score += min(auto_hits, 8) * 6.0
    score -= low_value_hits * 80.0
    if interior_hits == 0 and auto_hits == 0:
        score -= 120.0
    return score



def build_sheet2_and_csv(df, excel_path, target_dates):
    """LLM判定対象・画像URLあり・対象日付の一覧をSheet2とCSVに出力"""
    global SHEET2_RESULT
    feedback = editorial_feedback()
    excluded_urls = set(feedback.get("excluded_urls", []))
    selection = EDITION.config.get("selection", {})
    digest_window = {}
    if EDITION.id == "exterior":
        digest_window = collection_window(target_dates, EDITION.config.get("selection", {}).get("lookback_days", 7))
    issue_dates = {digest_window["issue_date"]} if digest_window else set(target_dates or [])
    if not issue_dates and df is not None and not df.empty and "日付" in df.columns:
        latest = pd.to_datetime(df["日付"], errors="coerce").max()
        if pd.notna(latest):
            issue_dates = {latest.strftime("%Y-%m-%d")}
    published = [dict(item, url=normalize_article_url(item["url"]))
                 for item in published_news(EDITION.content_dir / "news_data.js")
                 if normalize_article_url(item["url"]) not in excluded_urls
                 and not is_excluded_source(item["url"], EDITION.id)]
    published_by_id = {item.get("id"): item for item in published}
    published_aliases = {item["url"] for item in published if item.get("duplicateOf")}
    for item in published:
        representative = published_by_id.get(item.get("duplicateOf"))
        if representative is not None:
            representative["relatedUrls"] = list(dict.fromkeys([
                *representative.get("relatedUrls", []), item["url"], *item.get("relatedUrls", [])]))
    published = [item for item in published if not item.get("duplicateOf")]
    same_issue = {item["url"]: item for item in published if published_issue(item) in issue_dates}
    published_elsewhere = {item["url"] for item in published if published_issue(item) not in issue_dates}
    published_elsewhere.difference_update(same_issue)
    # Retries keep reviewed representatives, including missing checkpoint rows.
    # Alias records remain available via relatedUrls, never as new candidates.
    df = df.copy().astype(object) if df is not None else pd.DataFrame()
    if "URL" in df.columns:
        df["URL"] = df["URL"].map(normalize_article_url)
        df = df.loc[~df["URL"].map(lambda url: is_excluded_source(url, EDITION.id))].copy()
    for url, item in same_issue.items():
        source_row = published_row(item)
        source_row["関連URL"] = json.dumps(item.get("relatedUrls", []), ensure_ascii=False)
        published_evidence = extract_evidence(item)
        if any(published_evidence.values()):
            source_row.update({column: published_evidence[key] for key, column in EVIDENCE_COLUMNS.items()})
            source_row["採用根拠_状態"] = "検証済み"
        matching = df.index[df["URL"].eq(url)] if "URL" in df.columns else []
        if len(matching):
            for key, value in source_row.items():
                if key not in ("タイトル", "内容"):
                    if key not in df.columns:
                        df[key] = ""
                    df.loc[matching, key] = value
        else:
            df = pd.concat([df, pd.DataFrame([source_row])], ignore_index=True)
    if df is None or df.empty:
        csv_path = Path(excel_path).with_name("sheet2_llm_targets.csv")
        pd.DataFrame(columns=OUTPUT_COLUMNS).to_csv(csv_path, index=False, encoding="utf-8")
        SHEET2_RESULT = {"selected_count": 0, "candidate_count": 0, **digest_window, "source_dates": []}
        print("  Sheet2/CSV: 対象データなし")
        return
    col_country = "国"
    col_title = "タイトル"
    col_title_jp = "タイトル（日本語）"
    col_content = "内容"
    col_content_jp = "内容（日本語）"
    col_site = "出展サイト"
    col_image = "画像URL"
    col_url = "URL"
    col_llm = "LLM判定"
    col_image_judge = "画像判定"
    col_interior_score = "内装関連度"
    col_interior_reason = "内装判定理由"
    col_llm_post = "LLM後処理"
    col_date = "日付"

    work = df.copy()
    for col in [col_country, col_title, col_title_jp, col_content, col_content_jp, col_site, col_image, col_url, "関連URL", *EVIDENCE_COLUMNS.values(), "採用根拠_状態", col_llm, col_image_judge, col_interior_score, col_interior_reason, col_llm_post, col_date]:
        if col not in work.columns:
            work[col] = ""
    if EDITION.id == "exterior":
        for col in EXTERIOR_EDITORIAL_COLUMNS:
            if col not in work.columns:
                work[col] = ""
        for index, row in work.iterrows():
            category, topic = exterior_rules.news_category(row.get(col_title), row.get(col_content),
                                                           row.get("記事区分"), row.get("トレンド分類"))
            work.at[index, "記事区分"] = category
            work.at[index, "トレンド分類"] = topic

    # 日本語欄が空なら原文で補完
    work[col_title_jp] = work[col_title_jp].where(work[col_title_jp].astype(str).str.strip().ne(""), work[col_title])
    work[col_content_jp] = work[col_content_jp].where(work[col_content_jp].astype(str).str.strip().ne(""), work[col_content])

    filtered = work
    if target_dates:
        date_set = set(digest_window["collection_dates"] if EDITION.id == "exterior" else target_dates)
        dt = pd.to_datetime(filtered[col_date], errors="coerce")
        date_mask = dt.dt.strftime("%Y-%m-%d").isin(date_set)
        if EDITION.id == "exterior":
            paper_mask = filtered[col_country].apply(exterior_papers.is_paper)
            paper_dates = exterior_papers.paper_window(digest_window["issue_date"], selection.get("paper_lookback_days", 30))
            date_mask = (date_mask & ~paper_mask) | (paper_mask & bool(selection.get("papers_enabled")) & dt.dt.strftime("%Y-%m-%d").isin(paper_dates))
        filtered = filtered[date_mask]
    else:
        dt = pd.to_datetime(filtered[col_date], errors="coerce")
        if dt.notna().any():
            max_date = dt.max().date()
            filtered = filtered[dt.dt.date == max_date]
    dated_candidates = filtered.copy()
    filtered = filtered[~filtered[col_url].isin(published_elsewhere | published_aliases | excluded_urls)]

    # URLと画像URLが有効なものだけを公開候補にする。Google Newsの
    # 未解決リンクや途中で切れたURLは、本文・画像の誤結合につながる。
    url_mask = filtered[col_url].apply(lambda value: is_valid_article_url(value, allow_google_news=False)).astype(bool)
    filtered = filtered.loc[url_mask]

    # 画像URLあり（論文は例外で許容）。ロゴやGoogle Newsの共通画像は
    # 記事サムネイルとして扱わない。
    valid_image = (~filtered[col_image].apply(is_missing_url).astype(bool)) & (
        ~filtered[col_image].astype(str).apply(is_suspicious_image_url).astype(bool)
    )
    if EDITION.config.get("selection", {}).get("require_original_image", True):
        filtered = filtered[valid_image | (filtered[col_country] == "論文")]

    policy_decisions, policy_changed = [], False
    if EDITION.id == "interior":
        keep_indices = []
        for index, row in filtered.iterrows():
            article = collector_article(row)
            reason = motorcycle_exclusion(article, feedback.get("rules", []))
            if not reason:
                keep_indices.append(index)
            else:
                policy_decisions.append({"url": article["url"], "decision": "exclude", "reason": reason})
        # Filter before both normal selection and quota backfill. A low score
        # alone did not stop excluded vehicle classes from filling empty slots.
        filtered = filtered.loc[keep_indices].copy()
    if EDITION.id == "exterior":
        approved_scope = exterior_scope_rules(feedback.get("rules", []))
        keep_indices = []
        for index, row in filtered.iterrows():
            article = collector_article(row)
            policy = apply_editorial_policy(article, approved_scope, require_evidence=False)
            if article["url"] in same_issue or policy["decision"] == "keep":
                keep_indices.append(index)
            else:
                policy_decisions.append({"url": article["url"], "decision": policy["decision"], "reason": policy["reason"]})
        filtered = filtered.loc[keep_indices].copy()
    policy_result = {"editorial_policy_status": feedback.get("status", "missing"),
                     "editorial_held_count": sum(item["decision"] == "hold" for item in policy_decisions),
                     "editorial_excluded_count": sum(item["decision"] == "exclude" for item in policy_decisions),
                     "editorial_excluded_url_count": int(dated_candidates[col_url].isin(excluded_urls).sum())}
    policy_path = Path(excel_path).with_name("editorial_policy_review.json")
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_temp = policy_path.with_suffix(".json.tmp")
    policy_temp.write_text(json.dumps({"edition_id": EDITION.id, "policy_version": POLICY_VERSION,
                                      "vehicle_scope_version": INTERIOR_VEHICLE_SCOPE_VERSION if EDITION.id == "interior" else None,
                                      "target_dates": list(target_dates or []), "decisions": policy_decisions,
                                      **policy_result}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(policy_temp, policy_path)

    # Rank across the full period per country; final cross-country story
    # deduplication happens only after Japanese repair and language quarantine.
    filtered = filtered.copy()
    # related_sort_applied
    score_col = "\u95a2\u9023\u5ea6\u30b9\u30b3\u30a2"
    interior_sort_col = col_interior_score
    if score_col in filtered.columns:
        filtered[score_col] = pd.to_numeric(filtered[score_col], errors="coerce")
    if interior_sort_col in filtered.columns:
        filtered[interior_sort_col] = pd.to_numeric(filtered[interior_sort_col], errors="coerce")
    if filtered.empty:
        filtered["_sheet2_sort_score"] = pd.Series(dtype=float)
    else:
        filtered["_sheet2_sort_score"] = filtered.apply(
            lambda row: sheet2_candidate_sort_score(
                row,
                col_title,
                col_title_jp,
                col_content,
                col_content_jp,
                col_url,
                interior_sort_col,
                score_col,
            ),
            axis=1,
        )
    filtered["_order"] = range(len(filtered))
    filtered["_already_in_issue"] = filtered[col_url].isin(same_issue)
    llm_flag = filtered[col_llm].astype(str).str.strip()
    strict_selection = EDITION.id == "exterior"
    selection = EDITION.config.get("selection", {})
    result_groups = []
    for country_name, group in filtered.groupby(col_country, sort=False):
        sort_cols = ["_sheet2_sort_score"]
        ascending = [False]
        if strict_selection:
            sort_cols.insert(0, col_date)
            ascending.insert(0, False)
        if interior_sort_col in group.columns:
            sort_cols.append(interior_sort_col)
            ascending.append(False)
        if score_col in group.columns:
            sort_cols.append(score_col)
            ascending.append(False)
        sort_cols.append("_order")
        ascending.append(True)
        group = group.sort_values(sort_cols, ascending=ascending)
        if EDITION.id != "exterior" and str(country_name).strip() in ("\u8ad6\u6587", "paper", "papers"):
            # PubMed RSS is curated for this project; do not gate papers by LLM relevance.
            target_group = group
            extras = group.iloc[0:0]
        else:
            target_group = group[llm_flag.loc[group.index] == "\u5bfe\u8c61"]
            # Keep the country quota at 10. Prefer LLM targets, then backfill
            # with the best remaining candidates from the expanded source pool.
            extras = group[llm_flag.loc[group.index] != "\u5bfe\u8c61"]
            if strict_selection:
                issue_day = digest_window.get("issue_date", "")
                scores = pd.to_numeric(target_group[col_interior_score], errors="coerce")
                minimum = pd.Series([
                    ((selection.get("paper_minimum_score", 60),) * 2 if exterior_papers.is_paper(row.get(col_country)) else exterior_rules.selection_thresholds(selection, row.get(col_date), issue_day))[
                        1 if row.get("記事区分") == "trend" else 0]
                    for _, row in target_group.iterrows()], index=target_group.index, dtype=float)
                target_group = target_group[(scores >= minimum) & target_group["記事区分"].isin(("product", "trend"))]
                extras = group.iloc[0:0]
        selected = []
        selected_idx = set()
        limit = (selection.get("maximum_papers", 5) if EDITION.id == "exterior" else None) if exterior_papers.is_paper(country_name) else selection.get("maximum_per_country", 10)

        def add_rows(df_rows, max_added=None):
            nonlocal selected, selected_idx
            added = 0
            for idx, row in df_rows.iterrows():
                if (limit is not None and len(selected) >= limit) or (max_added is not None and added >= max_added):
                    return
                if idx in selected_idx:
                    continue
                selected.append(row)
                added += 1
                selected_idx.add(idx)
                if limit is not None and len(selected) >= limit:
                    return

        add_rows(group[group["_already_in_issue"]])
        if strict_selection:
            for day in sorted(target_group[col_date].astype(str).unique(), reverse=True):
                daily = target_group[target_group[col_date].astype(str).eq(day)]
                products = daily[daily["記事区分"].eq("product")]
                direct = products[~products["外装関連区分"].eq("transfer")]
                transfers = products[products["外装関連区分"].eq("transfer")]
                trends = daily[daily["記事区分"].eq("trend")]
                product_count = sum(row.get("記事区分") == "product" for row in selected)
                trend_count = sum(row.get("記事区分") == "trend" for row in selected)
                direct_slots = selection.get("product_priority_count", 6)
                if not transfers.empty and limit:
                    direct_slots = min(direct_slots, max(1, round(limit * 0.7)))
                add_rows(direct, max_added=max(0, direct_slots - product_count))
                add_rows(transfers, max_added=max(0, (round(limit * 0.3) if limit else 3) - sum(row.get("外装関連区分") == "transfer" for row in selected)))
                add_rows(direct, max_added=max(0, selection.get("product_priority_count", 6) - sum(row.get("記事区分") == "product" for row in selected)))
                add_rows(trends, max_added=max(0, selection.get("maximum_trends_per_country", 10) - trend_count))
                add_rows(products)
        else:
            add_rows(target_group)
        if limit is not None and len(selected) < limit:
            add_rows(extras)

        if selected:
            result_groups.append(pd.DataFrame(selected))
    if result_groups:
        filtered = pd.concat(result_groups, ignore_index=False)
    else:
        filtered = filtered.iloc[0:0]
    filtered = filtered.sort_values("_order")

    # Sheet2に載るスキップ済み（日本語未補完）を補完
    need_indices = []
    if not filtered.empty:
        for idx, row in filtered.iterrows():
            title_jp = str(row.get(col_title_jp, "")).strip()
            content_jp = str(row.get(col_content_jp, "")).strip()
            llm_post = str(row.get(col_llm_post, "")).strip()
            is_paper = str(row.get(col_country, "")).strip().lower() in {"論文", "paper", "papers"}
            if summary_language_problem(row.get(col_country), title_jp, content_jp) or (llm_post == "スキップ" and (not is_paper or EDITION.id == "exterior")):
                need_indices.append(idx)
        if need_indices:
            print(f"  Sheet2補完: {len(need_indices)}件")
            for n, idx in enumerate(need_indices, 1):
                row = work.loc[idx]
                summary_title, summary_body = summarize_article(
                    str(row.get(col_title, "")),
                    str(row.get(col_content, "")),
                    str(row.get(col_url, "")),
                    str(row.get(col_country, "")),
                )
                if summary_title:
                    work.at[idx, col_title_jp] = summary_title
                    filtered.at[idx, col_title_jp] = summary_title
                if summary_body:
                    work.at[idx, col_content_jp] = summary_body
                    filtered.at[idx, col_content_jp] = summary_body
                if summary_language_problem(row.get(col_country), summary_title, summary_body):
                    work.at[idx, col_llm_post] = "日本語化失敗"
                    filtered.at[idx, col_llm_post] = "日本語化失敗"
                elif str(row.get(col_llm_post, "")).strip() in {"スキップ", "日本語化失敗"}:
                    work.at[idx, col_llm_post] = "補完"
                    filtered.at[idx, col_llm_post] = "補完"
                if n == 1 or n % PROGRESS_EVERY == 0 or n == len(need_indices):
                    print(f"    進捗: {n}/{len(need_indices)}")

    # Keep failed source rows for explicit repair, but never send an untranslated
    # fallback to the publisher where it would stop all otherwise valid articles.
    quarantined = []
    failed_indices = []
    resolved_failure = False
    for idx, row in filtered.iterrows():
        problem = summary_language_problem(row.get(col_country), row.get(col_title_jp), row.get(col_content_jp))
        if problem:
            work.at[idx, col_llm_post] = "日本語化失敗"
            failed_indices.append(idx)
            quarantined.append({"url": str(row.get(col_url, "")), "country": str(row.get(col_country, "")),
                                "date": str(row.get(col_date, "")), "reason": problem})
            print(f"  [SUMMARY_QUARANTINED] {problem}: {row.get(col_url, '')}")
        elif str(row.get(col_llm_post, "")).strip() == "日本語化失敗":
            # A manually repaired row no longer needs its stale failure marker.
            work.at[idx, col_llm_post] = "補完"
            filtered.at[idx, col_llm_post] = "補完"
            resolved_failure = True
    selected_before_quarantine = len(filtered)
    filtered = filtered.drop(index=failed_indices)
    all_summaries_failed = bool(quarantined) and filtered.empty
    # The final identity check sees resolved URLs and finished Japanese text
    # across every country. Never put discarded stories back to fill a quota.
    priority_cols = ["_already_in_issue"] + ([col_date] if strict_selection else []) + ["_sheet2_sort_score", "_order"]
    ranked = filtered.sort_values(priority_cols, ascending=[False] * (len(priority_cols) - 1) + [True])
    candidates = [dict(collector_article(row), _collector_index=idx) for idx, row in ranked.iterrows()]
    kept_articles, duplicate_decisions = deduplicate_articles(
        candidates, published, issue_date=max(issue_dates) if issue_dates else None,
        history_days=selection.get("duplicate_history_days", 14), protected_urls=same_issue)
    filtered = filtered.loc[[item["_collector_index"] for item in kept_articles]].copy()
    for item in kept_articles:
        index = item["_collector_index"]
        related_json = json.dumps(item.get("relatedUrls", []), ensure_ascii=False)
        filtered.at[index, "関連URL"] = related_json
        work.at[index, "関連URL"] = related_json
    filtered = filtered.sort_values("_order")
    filtered = filtered.drop(columns=["_order", "_sheet2_sort_score", "_already_in_issue"], errors="ignore")
    deduplication_result = {"duplicate_count": len(duplicate_decisions),
                            "duplicate_decisions": duplicate_decisions}
    dedup_path = Path(excel_path).with_name("deduplication_review.json")
    dedup_path.parent.mkdir(parents=True, exist_ok=True)
    dedup_temp = dedup_path.with_suffix(".json.tmp")
    dedup_temp.write_text(json.dumps({"edition_id": EDITION.id, "target_dates": list(target_dates or []),
                                    "candidate_count": len(ranked), "selected_count": len(filtered),
                                    **deduplication_result}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(dedup_temp, dedup_path)
    quarantine_result = {"quarantined_count": len(quarantined),
                         "quarantined_urls": [row["url"] for row in quarantined]}
    if need_indices or quarantined or resolved_failure or duplicate_decisions or policy_changed:
        # Saving failed rows is part of successful partial publication, not an
        # optional best-effort write. Do not lose the operator's repair input.
        try:
            save_with_hyperlinks(work, excel_path)
        except Exception as error:
            raise SummaryQuarantineError("Could not preserve source rows for summary repair") from error
    quarantine_path = Path(excel_path).with_name("summary_quarantine.json")
    quarantine_path.parent.mkdir(parents=True, exist_ok=True)
    quarantine_receipt = {"edition_id": EDITION.id, "target_dates": list(target_dates or []),
                          "updated_at": datetime.now().astimezone().isoformat(),
                          "source_file": str(Path(excel_path).resolve()),
                          "selected_before_quarantine": selected_before_quarantine,
                          "selected_count": len(filtered), "articles": quarantined,
                          "duplicate_count": len(duplicate_decisions), **quarantine_result}
    quarantine_temp = quarantine_path.with_suffix(".json.tmp")
    try:
        quarantine_temp.write_text(json.dumps(quarantine_receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(quarantine_temp, quarantine_path)
    except OSError as error:
        raise SummaryQuarantineError("Could not record quarantined summary selection") from error
    if quarantined:
        print(f"  [SUMMARY_QUARANTINE] 公開候補 {len(filtered)}件、未翻訳保留 {len(quarantined)}件（原文・失敗状態を保存）")
    if all_summaries_failed:
        SHEET2_RESULT = {"selected_count": 0, "candidate_count": len(dated_candidates),
                         "source_dates": [], **digest_window, **quarantine_result}
        raise SummaryQuarantineError("All selected summaries are untranslated; original rows retained for manual repair")

    # Retain source prices for validation when publication resumes without the LLM.
    sheet_cols = [col_country, col_date, col_title_jp, col_content_jp, col_site, col_image, col_url, "関連URL", *EVIDENCE_COLUMNS.values(), "採用根拠_状態", col_llm, col_image_judge, col_interior_score, col_interior_reason, col_title, col_content]
    if EDITION.id == "exterior":
        sheet_cols.extend(EXTERIOR_EDITORIAL_COLUMNS)
    sheet2_df = filtered[sheet_cols].copy()
    if col_date in sheet2_df.columns:
        sheet2_df[col_date] = pd.to_datetime(sheet2_df[col_date], errors="coerce").dt.strftime("%Y-%m-%d")

    excel_path_str = str(excel_path).lower()
    if not excel_path_str.endswith(".csv"):
        # Sheet2書き込み
        with pd.ExcelWriter(excel_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
            sheet2_df.to_excel(writer, index=False, sheet_name="Sheet2")

        # Sheet2のURLをハイパーリンク化
        wb = load_workbook(excel_path)
        if "Sheet2" in wb.sheetnames:
            ws = wb["Sheet2"]
            headers_row = [cell.value for cell in ws[1]]
            def apply_hyperlink(column_name):
                if column_name not in headers_row:
                    return
                col_idx = headers_row.index(column_name) + 1
                for row_idx in range(2, ws.max_row + 1):
                    cell = ws.cell(row=row_idx, column=col_idx)
                    val = cell.value
                    if val and isinstance(val, str) and val.startswith("http"):
                        cell.hyperlink = val
                        cell.style = "Hyperlink"
            apply_hyperlink(col_image)
            apply_hyperlink(col_url)
            wb.save(excel_path)

    # CSV出力（リンク誤結合/改行対策）
    csv_path = Path(excel_path).with_name("sheet2_llm_targets.csv")
    sheet2_csv = sheet2_df.copy()
    for col in sheet2_csv.columns:
        if sheet2_csv[col].dtype == object:
            sheet2_csv[col] = sheet2_csv[col].astype(str).str.replace("\r\n", " ", regex=False)
            sheet2_csv[col] = sheet2_csv[col].str.replace("\n", " ", regex=False)
            sheet2_csv[col] = sheet2_csv[col].str.replace("\r", " ", regex=False)
    sheet2_csv.to_csv(csv_path, index=False, quoting=csv.QUOTE_ALL, encoding="utf-8", lineterminator="\n")
    SHEET2_RESULT = {"selected_count": len(sheet2_csv), "candidate_count": len(dated_candidates),
                     "selected_by_country": dict(Counter(sheet2_csv[col_country].tolist())),
                     **quarantine_result, **deduplication_result, **policy_result}
    if EDITION.id == "exterior":
        selected_urls = set(sheet2_csv[col_url].astype(str))
        selected_indices = set(filtered.index)
        duplicate_urls = {item["url"] for item in duplicate_decisions}
        reasons = []
        for index, row in dated_candidates.iterrows():
            score = normalize_interior_score(row.get(col_interior_score))
            product_min, trend_min = exterior_rules.selection_thresholds(
                selection, row.get(col_date), digest_window.get("issue_date", ""))
            threshold = trend_min if row.get("記事区分") == "trend" else product_min
            if index in selected_indices:
                reason = "selected"
            elif str(row.get(col_url)) in published_elsewhere:
                reason = "already_published_in_another_issue"
            elif str(row.get(col_url)) in published_aliases:
                reason = "published_duplicate_alias"
            elif str(row.get(col_url)) in excluded_urls:
                reason = "reviewed_hidden_url"
            elif str(row.get(col_url)) in duplicate_urls or str(row.get(col_url)) in selected_urls:
                reason = "duplicate_story"
            elif str(row.get(col_url)) in quarantine_result["quarantined_urls"]:
                reason = "summary_language_failed"
            elif not is_valid_article_url(row.get(col_url), allow_google_news=False):
                reason = "invalid_url"
            elif str(row.get(col_llm)).strip() != "対象":
                reason = "not_relevant_or_unclassified"
            elif score is None or score < threshold:
                reason = "below_score_threshold"
            elif row.get("記事区分") not in ("product", "trend"):
                reason = "unsupported_category"
            else:
                reason = "country_or_category_limit"
            reasons.append(reason)
        review = dated_candidates[[col_country, col_date, col_title, col_title_jp, col_url, col_llm,
                                   col_interior_score, col_interior_reason, *EXTERIOR_EDITORIAL_COLUMNS]].copy()
        review["選別結果"] = reasons
        review.to_csv(Path(excel_path).with_name("selection_review.csv"), index=False, encoding="utf-8-sig")
        SHEET2_RESULT.update(selection_outcomes=dict(Counter(reasons)),
                             selected_by_category=dict(Counter(sheet2_csv["記事区分"].tolist())),
                             selected_by_country=dict(Counter(sheet2_csv[col_country].tolist())),
                             source_dates=sorted(set(sheet2_csv[col_date].tolist())),
                             selected_current_day_count=int(sheet2_csv[col_date].eq(digest_window["issue_date"]).sum()),
                             selected_lookback_count=int(sheet2_csv[col_date].ne(digest_window["issue_date"]).sum()),
                             papers_enabled=bool(selection.get("papers_enabled")),
                             paper_lookback_start=exterior_papers.paper_window(digest_window["issue_date"], selection.get("paper_lookback_days", 30))[0],
                             maximum_papers=int(selection.get("maximum_papers", 5)),
                             editorial_policy_version=exterior_scope.POLICY_VERSION,
                             selected_by_development_lane=dict(Counter(sheet2_csv["外装関連区分"].tolist())),
                             **digest_window)

    if OUTPUT_PAPERS_SHEET2 and EDITION.id != "exterior":
        build_papers_sheet2(work, excel_path, target_dates)

    print(f"  Sheet2/CSV 出力: {len(sheet2_df)}件, {csv_path}")

# ========== ソース1: 検証済みRSSフィード ==========
def build_papers_sheet2(df, excel_path, target_dates):
    """Build papers_sheet2.csv for LLM target rows."""
    if df is None or df.empty:
        print("  Papers/CSV: no data")
        return
    col_country = "\u56fd"
    col_title = "\u30bf\u30a4\u30c8\u30eb"
    col_title_jp = "\u30bf\u30a4\u30c8\u30eb\uff08\u65e5\u672c\u8a9e\uff09"
    col_content = "\u5185\u5bb9"
    col_content_jp = "\u5185\u5bb9\uff08\u65e5\u672c\u8a9e\uff09"
    col_site = "\u51fa\u5c55\u30b5\u30a4\u30c8"
    col_image = "\u753b\u50cfURL"
    col_url = "URL"
    col_llm = "LLM\u5224\u5b9a"
    col_date = "\u65e5\u4ed8"

    work = df.copy()
    for col in [col_country, col_title, col_title_jp, col_content, col_content_jp, col_site, col_image, col_url, col_llm, col_date]:
        if col not in work.columns:
            work[col] = ""

    # Fill JP fields if empty
    work[col_title_jp] = work[col_title_jp].where(
        work[col_title_jp].astype(str).str.strip().ne(""), work[col_title]
    )
    work[col_content_jp] = work[col_content_jp].where(
        work[col_content_jp].astype(str).str.strip().ne(""), work[col_content]
    )

    filtered = work[work[col_country] == "\u8ad6\u6587"]
    if target_dates:
        date_set = set(target_dates)
        dt = pd.to_datetime(filtered[col_date], errors="coerce")
        filtered = filtered[dt.dt.strftime("%Y-%m-%d").isin(date_set)]

    # PubMed RSS is curated upstream; export papers regardless of LLM relevance flag.
    filtered = filtered[
        (filtered[col_country].astype(str).str.strip() == "\u8ad6\u6587")
        | (filtered[col_llm].astype(str).str.strip() == "\u5bfe\u8c61")
    ]

    sheet_cols = [col_country, col_date, col_title_jp, col_content_jp, col_site, col_image, col_url]
    papers_df = filtered[sheet_cols].copy()
    if col_date in papers_df.columns:
        papers_df[col_date] = pd.to_datetime(papers_df[col_date], errors="coerce").dt.strftime("%Y-%m-%d")

    for col in papers_df.columns:
        if papers_df[col].dtype == object:
            papers_df[col] = papers_df[col].astype(str).str.replace("\r\n", " ", regex=False)
            papers_df[col] = papers_df[col].str.replace("\n", " ", regex=False)
            papers_df[col] = papers_df[col].str.replace("\r", " ", regex=False)

    papers_path = Path(excel_path).with_name("papers_sheet2.csv")
    papers_df.to_csv(papers_path, index=False, quoting=csv.QUOTE_ALL, encoding="utf-8-sig", lineterminator="\n")
    print(f"  Papers/CSV output: {len(papers_df)} rows, {papers_path}")

def build_rss_feed_list(path=None):
    path = path or EDITION.runtime_dir / "rss_feed_list.csv"
    """Write current RSS_FEEDS to csv."""
    rows = []
    for feed in RSS_FEEDS:
        rows.append({
            "\u56fd": feed.get("country", ""),
            "\u51fa\u5c55\u30b5\u30a4\u30c8": feed.get("name", ""),
            "RSS URL": feed.get("url", ""),
        })
    if not rows:
        return
    df_list = pd.DataFrame(rows)
    df_list.to_csv(path, index=False, quoting=csv.QUOTE_ALL, encoding="utf-8-sig", lineterminator="\n")
    print(f"  RSS\u30d5\u30a3\u30fc\u30c9\u4e00\u89a7\u3092\u51fa\u529b: {path}")

def fetch_from_rss(target_dates):
    print("\n=== RSSフィード ===")
    results = []
    
    for feed_info in RSS_FEEDS:
        name = feed_info["name"]
        url = feed_info["url"]
        country = feed_info["country"]
        SOURCE_FETCH_COUNTS["attempted"] += 1
        
        try:
            timeout = 10
            retries = 1
            if country == "論文" or "pubmed.ncbi.nlm.nih.gov" in url:
                timeout = 30
                retries = 2
            response = None
            for _ in range(retries):
                response = requests.get(url, headers=HEADERS, timeout=timeout)
                if response and response.status_code == 200:
                    break
            
            if response and response.status_code == 200:
                feed = feedparser.parse(response.content)
                if getattr(feed, "version", ""):
                    SOURCE_FETCH_COUNTS["succeeded"] += 1
                if EDITION.id == "exterior" and exterior_papers.is_paper(country):
                    selection = EDITION.config.get("selection", {})
                    if selection.get("papers_enabled") and feed_info.get("adapter") == "jstage-paper" and target_dates:
                        results.extend(exterior_papers.collect_entries(feed.entries, name, max(target_dates), requests.get, HEADERS, selection.get("paper_lookback_days", 30)))
                    continue
                rss_item_image_map = extract_item_image_map_from_rss_xml(response.content)
                count = 0
                skipped_feed_images = 0
                
                for entry in feed.entries:
                    title = entry.get("title", "")
                    link = entry.get("link", "")
                    published = entry.get("published", "") or entry.get("updated", "")
                    pub_date = parse_date(published)
                    if not pub_date:
                        continue
                    if not is_target_date(pub_date, target_dates):
                        continue
                    if is_excluded_source(link, EDITION.id):
                        continue
                    include_pattern = feed_info.get("include_pattern")
                    if include_pattern and not re.search(
                        include_pattern, f"{title} {entry.get('summary', '')}", re.IGNORECASE
                    ):
                        continue
                    # Newly approved feeds must carry an article image in the
                    # feed itself. Do not turn an image-less entry into a match
                    # through page scraping or browser fallback.
                    image_url_from_item = extract_image_from_rss(
                        {"link": link, "image": rss_item_image_map.get(link, "")}, base_url=url)
                    image_url = image_url_from_item or extract_image_from_rss(entry, base_url=url)
                    require_feed_image = feed_info.get("require_feed_image") is True
                    if require_feed_image and not image_url:
                        skipped_feed_images += 1
                        continue
                    
                    desc = ""
                    if 'summary' in entry:
                        desc = BeautifulSoup(str(entry.get("summary", "")), "html.parser").get_text()
                    # Google News??????????URL???????????
                    resolved_link = resolve_final_url(link)
                    if is_excluded_source(resolved_link, EDITION.id):
                        continue
                    if not desc and resolved_link:
                        desc = fetch_meta_description(resolved_link)
                    # ??URL?RSS?????
                    if image_url and "yimg.jp" in str(image_url).lower():
                        image_url = choose_best_yimg_variant(image_url)
                    if is_missing_url(image_url):
                        image_url = fetch_image_from_page(resolved_link) if resolved_link else ""
                    if is_missing_url(image_url):
                        # Playwright???URL?????????
                        # PR TIMES OG images are server-rendered; no browser or
                        # generated image is needed if an image cannot be found.
                        resolved_pw, image_pw = (None, None) if feed_info.get("require_article_image") else resolve_with_playwright(resolved_link or link)
                        if resolved_pw:
                            resolved_link = resolved_pw
                        if image_pw:
                            image_url = image_pw
                    # Yahoo yimg placeholder: fallback to og:image
                    if image_url and is_yimg_placeholder(image_url):
                        if require_feed_image:
                            skipped_feed_images += 1
                            continue
                        alt = fetch_image_from_page(resolved_link) if resolved_link else ""
                        if alt:
                            image_url = alt
                    if feed_info.get("require_article_image") and (
                        is_missing_url(image_url) or is_suspicious_image_url(image_url)
                    ):
                        skipped_feed_images += 1
                        continue
                    results.append({
                        "国": country,
                        "検索ワード": "RSS",
                        "タイトル": title,
                        "日付": pub_date,
                        "内容": desc[:300] if desc else "",
                        "出展サイト": name,
                        "画像URL": image_url,
                        "URL": link,
                        "ソース": name
                    })
                    count += 1
                
                if count > 0:
                    print(f"  ✓ [{name}] {count}件")
                if skipped_feed_images:
                    print(f"  [RSS_IMAGE_REQUIRED] [{name}] 必須画像なし/プレースホルダー {skipped_feed_images}件を除外")
                    
        except KeyboardInterrupt:
            print("  ✗ RSS取得を中断しました。")
            break
        except Exception as e:
            print(f"  ✗ [{name}] エラー")
        
        time.sleep(0.3)
    
    print(f"  RSS合計: {len(results)}件")
    return results

# ========== ソース2: Bing News 検索（Google News代替）==========
def fetch_from_bing_search(target_dates, *, policy_queries=None):
    """Bing News RSS検索（キーワード検索対応）"""
    print("\n=== Bing News 検索 ===")
    results = []
    policy_feeds_read = 0
    
    for country, settings in COUNTRY_SETTINGS.items():
        market = settings["bing_market"]
        keywords = policy_queries.get(country, []) if policy_queries is not None else edition_search_keywords(settings)
        
        print(f"  [{country}] 検索中...")
        country_count = 0
        force_skip = False
        
        for keyword in keywords:
            if force_skip:
                break
            encoded_keyword = quote(keyword)
            # Policy searches may cover several news dates after a weekend.
            date_filter = "" if policy_queries is not None else "%20" + quote(search_date_clause(target_dates))
            rss_url = f"https://www.bing.com/news/search?q={encoded_keyword}{date_filter}&format=rss&mkt={market}"
            
            try:
                response = requests.get(rss_url, headers=HEADERS, timeout=10)
                
                if response.status_code == 200:
                    content_type = response.headers.get("Content-Type", "").lower()
                    if ("xml" not in content_type) and (b"<rss" not in response.content[:200]):
                        print(f"    -> {country} / {keyword[:10]}... RSSで返っておらず（HTML/制限の可能性）")
                        if country == "中国":
                            force_skip = True  # 中国マーケットがHTMLなら後続キーワードをスキップ
                        continue
                    feed = feedparser.parse(response.content)
                    if policy_queries is not None and (feed.entries or not feed.bozo):
                        policy_feeds_read += 1
                    
                    entries = feed.entries[:15]
                    if policy_queries is not None:
                        entries = [entry for entry in feed.entries if
                                   parse_date(entry.get("published", "")) in target_dates][:5]
                    for entry in entries:
                        title = entry.get("title", "")
                        link = entry.get("link", "")
                        published = entry.get("published", "")
                        
                        pub_date = parse_date(published)
                        if not pub_date:
                            continue
                        if not is_target_date(pub_date, target_dates):
                            continue

                        desc = BeautifulSoup(entry.get("summary", ""), "html.parser").get_text()
                        image_url = "" if policy_queries is not None else extract_image_from_rss(entry)
                        # Bingリンクが msn/bing の場合も最終URLを解決して画像再取得
                        resolved_link = resolve_final_url(link)
                        if is_excluded_source(link, EDITION.id) or is_excluded_source(resolved_link, EDITION.id):
                            continue
                        if policy_queries is None and resolved_link and is_missing_url(image_url):
                            image_url = fetch_image_from_page(resolved_link)

                        results.append({
                            "国": country,
                            "検索ワード": keyword,
                            "タイトル": title,
                            "日付": pub_date,
                            "内容": desc[:300],
                            "出展サイト": get_domain(link),
                            "画像URL": image_url,
                            "URL": resolved_link or link,
                            "ソース": "Bing検索"
                        })
                        country_count += 1
                        
            except:
                pass
            
            time.sleep(0.5)
        
        if country_count > 0:
            print(f"    -> {country_count}件")
        else:
            print("    -> 0件（RSS無し/日付不一致/重複の可能性）")
    
    print(f"  Bing検索合計: {len(results)}件")
    if policy_queries is not None and not policy_feeds_read:
        raise RuntimeError("法規の専用検索を取得できません")
    return results

# ========== ソース3: DuckDuckGo News 検索 ==========
def fetch_from_duckduckgo(target_dates):
    """DuckDuckGo News検索"""
    print("\n=== DuckDuckGo News 検索 ===")
    results = []
    
    if not DDGS_AVAILABLE:
        print("  ✗ duckduckgo-search がインストールされていません")
        return results
    
    # 地域設定
    region_map = {
        "日本": "jp-jp",
        "米国": "us-en",
        "インド": "in-en",
        "中国": "cn-zh",
        "欧州": "uk-en"
    }
    
    try:
        ddgs = DDGS()
        
        for country, settings in COUNTRY_SETTINGS.items():
            region = region_map.get(country, "wt-wt")
            # 各国から代表キーワードを拡大して検索件数を増やす
            keywords = edition_search_keywords(settings, DUCKDUCKGO_KEYWORD_LIMIT)
            
            print(f"  [{country}] 検索中...")
            country_count = 0
            
            for keyword in keywords:
                try:
                    news_results = ddgs.news(
                        keywords=keyword,
                        region=region,
                        safesearch="off",
                        # 直近1週間を取得し、後段で「昨日」に絞り込む
                        timelimit="w",
                        max_results=25
                    )
                    
                    for item in news_results:
                        title = item.get("title", "")
                        url = item.get("url", "")
                        body = item.get("body", "")
                        date_str = item.get("date", "")
                        source = item.get("source", "")
                        image_url = item.get("image") or item.get("img") or ""
                        
                        pub_date = parse_date(date_str)
                        if not pub_date:
                            # timestamp があれば補完
                            ts = item.get("timestamp")
                            if ts:
                                try:
                                    pub_date = datetime.fromtimestamp(int(ts), JST if EDITION.id == "exterior" else None).strftime('%Y-%m-%d')
                                except:
                                    pass
                        # 明確に日付が判定できない場合はスキップして精度を担保
                        if not pub_date:
                            continue
                        
                        if not is_target_date(pub_date, target_dates):
                            continue
                        
                        results.append({
                            "国": country,
                            "検索ワード": keyword,
                            "タイトル": title,
                            "日付": pub_date,
                            "内容": body[:300] if body else "",
                            "出展サイト": source,
                            "画像URL": image_url,
                            "URL": url,
                            "ソース": "DuckDuckGo"
                        })
                        country_count += 1
                        
                except Exception as e:
                    pass
                
                time.sleep(1)  # レート制限対策
            
            if country_count > 0:
                print(f"    -> {country_count}件")
            else:
                print("    -> 0件（DuckDuckGoでヒット無し/日付不一致の可能性）")
                
    except Exception as e:
        print(f"  ✗ エラー: {e}")
    
    print(f"  DuckDuckGo合計: {len(results)}件")
    return results

# ========== ソース4: Google News RSS ==========
def fetch_from_google_news(target_dates):
    """Google News RSS（少量・限定キーワードで実行）"""
    print("\n=== Google News RSS ===")
    results = []
    
    google_news_regions = {
        "日本": {"hl": "ja", "gl": "JP", "ceid": "JP:ja"},
        "米国": {"hl": "en-US", "gl": "US", "ceid": "US:en"},
        "欧州": {"hl": "en-GB", "gl": "GB", "ceid": "GB:en"},
        "中国": {"hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"},
        "インド": {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
    }
    
    for country, region_params in google_news_regions.items():
        keywords = google_news_search_keywords(country, target_dates)
        event_queries = event_collection.search_keywords(country, target_dates)
        print(f"  [{country}] 検索中...")
        country_count = 0
        
        for keyword in keywords:
            encoded_keyword = quote(keyword)
            date_clause = search_date_clause(target_dates)
            if keyword in event_queries:
                # Monday's digest and later retries can cover more than the last 24 hours.
                first = datetime.fromisoformat(min(target_dates)) - timedelta(days=1)
                last = datetime.fromisoformat(max(target_dates)) + timedelta(days=1)
                date_clause = f"after:{first.date()} before:{last.date()}"
            rss_url = (
                f"https://news.google.com/rss/search?q={encoded_keyword}%20{quote(date_clause)}"
                f"&hl={region_params['hl']}&gl={region_params['gl']}&ceid={region_params['ceid']}"
            )
            
            try:
                response = requests.get(rss_url, headers=HEADERS, timeout=10)
                if response.status_code != 200:
                    print(f"    -> {keyword[:10]}... 取得失敗 HTTP {response.status_code}")
                    continue
                
                feed = feedparser.parse(response.content)
                entries = feed.entries
                if keyword in event_queries:
                    # Event RSS is relevance-ordered and may begin with old
                    # announcements. Apply the date window before the fetch cap.
                    entries = [entry for entry in entries if is_target_date(
                        parse_date(entry.get("published", "") or entry.get("updated", "")), target_dates)]
                    entries.sort(key=lambda entry: parse_date(entry.get("published", "") or entry.get("updated", "")) or "", reverse=True)
                for entry in entries[:15]:
                    title = entry.get("title", "")
                    link = entry.get("link", "")
                    published = entry.get("published", "") or entry.get("updated", "")
                    
                    pub_date = parse_date(published)
                    if not pub_date:
                        continue
                    if not is_target_date(pub_date, target_dates):
                        continue
                    
                    desc = BeautifulSoup(str(entry.get("summary", "")), "html.parser").get_text()
                    # Google News??????????URL???????????
                    resolved_link = resolve_final_url(link)
                    # ??URL?RSS?????
                    image_url = extract_image_from_rss(entry)
                    if image_url and "yimg.jp" in str(image_url).lower():
                        image_url = choose_best_yimg_variant(image_url)
                    if is_missing_url(image_url):
                        image_url = fetch_image_from_page(resolved_link) if resolved_link else ""
                    if is_missing_url(image_url):
                        # Playwright???URL?????????
                        resolved_pw, image_pw = resolve_with_playwright(resolved_link or link)
                        if resolved_pw:
                            resolved_link = resolved_pw
                        if image_pw:
                            image_url = image_pw
                    results.append({
                        "国": country,
                        "検索ワード": keyword,
                        "タイトル": title,
                        "日付": pub_date,
                        "内容": desc[:300] if desc else "",
                        "出展サイト": get_domain(link),
                        "画像URL": image_url,
                        "URL": resolved_link or link,
                        "ソース": "GoogleNews"
                    })
                    country_count += 1
            except Exception as e:
                print(f"    -> {keyword[:10]}... 取得エラー {e}")
            
            time.sleep(0.5)
        
        if country_count > 0:
            print(f"    -> {country_count}件")
        else:
            print("    -> 0件（ヒット無し/日付不一致/重複の可能性）")
    
    print(f"  Google News合計: {len(results)}件")
    return results

# ========== ソース5: NewsAPI ==========
def fetch_from_newsapi(target_dates):
    print("\n=== NewsAPI.org ===")
    results = []
    
    if target_dates:
        try:
            dates_dt = [datetime.strptime(d, "%Y-%m-%d") for d in target_dates]
            from_date = min(dates_dt).strftime("%Y-%m-%d")
            to_date = max(dates_dt).strftime("%Y-%m-%d")
            if EDITION.id == "exterior":
                from_date = (min(dates_dt) - timedelta(days=1)).strftime("%Y-%m-%d")
                to_date = (max(dates_dt) + timedelta(days=1)).strftime("%Y-%m-%d")
        except Exception:
            from_date = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
            to_date = datetime.now().strftime('%Y-%m-%d')
    else:
        from_date = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        to_date = datetime.now().strftime('%Y-%m-%d')
    
    # 各国から代表キーワードを選択（API制限のため少なめ）
    keywords_to_search = []
    for country, settings in COUNTRY_SETTINGS.items():
        lang = settings["lang"]
        for kw in edition_search_keywords(settings, NEWSAPI_KEYWORD_LIMIT):
            keywords_to_search.append((kw, lang, country))
    
    for keyword, lang, country in keywords_to_search:
        params = {
            "q": keyword,
            "from": from_date,
            "to": to_date,
            "language": lang,
            "sortBy": "publishedAt",
            "pageSize": 30,
            "apiKey": NEWSAPI_KEY
        }
        
        try:
            response = requests.get(NEWSAPI_ENDPOINT, params=params, timeout=15)
            
            if response.status_code == 200:
                data = response.json()
                articles = data.get("articles", [])
                count = 0
                
                for article in articles:
                    pub_date = parse_date(article.get("publishedAt", "")) if EDITION.id == "exterior" else article.get("publishedAt", "")[:10]
                    if not is_target_date(pub_date, target_dates):
                        continue
                    image_url = article.get("urlToImage", "")
                        
                    results.append({
                        "国": country,
                        "検索ワード": keyword,
                        "タイトル": article.get("title", ""),
                        "日付": pub_date,
                        "内容": article.get("description", "") or "",
                        "出展サイト": article.get("source", {}).get("name", ""),
                        "画像URL": image_url,
                        "URL": article.get("url", ""),
                        "ソース": "NewsAPI"
                    })
                    count += 1
                
                if count > 0:
                    print(f"  ✓ [{country}] {keyword[:15]}...: {count}件")
                    
            elif response.status_code == 429:
                print(f"  ✗ レート制限到達")
                break
                
        except:
            pass
        
        time.sleep(0.5)
    
    print(f"  NewsAPI合計: {len(results)}件")
    return results

def enrich_results(items, label="新規", existing_df=None, save_path=None):
    """関連度スコアと日本語要約を付与する"""
    items = filter_sources(items, EDITION.id)
    total = len(items)
    if total:
        print(f"  [{label}] 関連度・翻訳処理 {total}件 開始")
    if total and USE_LLM:
        # Collection can outlast the preload TTL; a JIT reload would use
        # LM Studio's defaults (4 slots) and can crash on memory.
        _ensure_llm_model_loaded()
    missing_img_urls = []
    for idx, item in enumerate(items, 1):
        early_assessment = None
        title = item.get("タイトル", "")
        content = str(item.get("内容", "")).strip()
        item["内容"] = content
        score, rel_label, hits = compute_relevance(title, content)
        item["関連度スコア"] = score
        item["関連度"] = rel_label
        item["関連キーワード"] = ", ".join(hits)
        item.setdefault("内装関連度", "")
        item.setdefault("内装判定理由", "")
        item.setdefault("HTML取得", "可能")
        item.setdefault("LLM判定", "")
        item.setdefault("画像判定", "")
        item.setdefault("LLM後処理", "")
        
        country = item.get("国", "")
        source = item.get("ソース", "")
        url_value = item.get("URL")
        if not USE_LLM:
            heuristic_target = bool(hits) or is_interior_related(title, content) or score >= 0.25
            item["LLM判定"] = "対象" if heuristic_target else "非対象"
            item["内装関連度"] = int(max(0, min(100, round(score * 100))))
            item["内装判定理由"] = "キーワード関連度による高速判定"
            if not is_missing_url(item.get("画像URL")):
                item["画像判定"] = "あり"
        # LLM判定（関連性のみ）を先に実施
        llm_relevance = ""
        is_paper_item = str(country).strip() in ("\u8ad6\u6587", "paper", "papers")
        if is_paper_item and EDITION.id != "exterior":
            item["LLM\u5224\u5b9a"] = "\u5bfe\u8c61"
        elif USE_LLM and EDITION.id != "exterior":
            llm_relevance, _ = call_llm_classify(title, content, "", mode="relevance")
            if llm_relevance:
                item["LLM判定"] = llm_relevance
        # GoogleNewsのURLは強制的に解決を試みる
        if source == "GoogleNews" and isinstance(url_value, str) and "news.google.com" in url_value:
            resolved_pw, image_pw = resolve_with_playwright(url_value)
            if resolved_pw and is_valid_article_url(resolved_pw, allow_google_news=False):
                item["URL"] = resolved_pw
            if image_pw and is_missing_url(item.get("画像URL")):
                item["画像URL"] = image_pw
            url_value = item.get("URL")
        # なお残る news.google.com や空欄はタイトル検索で補完
        if source == "GoogleNews" and (not item.get("URL") or (isinstance(item.get("URL"), str) and "news.google.com" in item.get("URL"))):
            guessed = search_article_url(title, country)
            if guessed and is_valid_article_url(guessed, allow_google_news=False):
                item["URL"] = guessed
                if is_missing_url(item.get("画像URL")) or is_suspicious_image_url(str(item.get("画像URL", ""))):
                    guessed_image = fetch_image_from_page(guessed)
                    if guessed_image and not is_suspicious_image_url(guessed_image):
                        item["画像URL"] = guessed_image
        if FETCH_MISSING_IMAGES and not (EDITION.id == "exterior" and is_paper_item) and item.get("URL") and (
            is_missing_url(item.get("画像URL")) or is_suspicious_image_url(str(item.get("画像URL", "")))
        ):
            resolved = resolve_final_url(item.get("URL"))
            item["URL"] = resolved
            missing_img_urls.append(resolved)
            if is_missing_url(item.get("画像URL")) or is_suspicious_image_url(str(item.get("画像URL", ""))):
                resolved_pw, image_pw = resolve_with_playwright(resolved)
                if resolved_pw and is_valid_article_url(resolved_pw, allow_google_news=False):
                    item["URL"] = resolved_pw
                if image_pw and not is_suspicious_image_url(image_pw):
                    item["画像URL"] = image_pw
        if is_excluded_source(item.get("URL"), EDITION.id):
            item.update({"HTML取得": "×", "LLM判定": "非対象", "LLM後処理": "出典除外"})
            continue
        # Google Newsは実記事URLまで解決できたものだけを採用する。
        if source == "GoogleNews" and not is_valid_article_url(item.get("URL"), allow_google_news=False):
            item["HTML取得"] = "×"
            item["URL"] = ""
            item["画像URL"] = ""
            item["LLM判定"] = "非対象"
            item["LLM後処理"] = "スキップ"
        if EDITION.id == "exterior" and USE_LLM and is_valid_article_url(item.get("URL"), allow_google_news=False):
            # RSS snippets often omit the very exterior details or market data
            # needed for the first decision. Fetch once, reuse the summary cache.
            article_text = "" if is_paper_item else fetch_article_text(item.get("URL"))
            if len(article_text) >= 150:
                content = article_text
                item["内容"] = content
            if unusable_text(content):
                item["HTML取得"] = "×"
                item["LLM判定"] = ""
                item["LLM後処理"] = "本文取得失敗"
                record_exterior_llm_failure("relevance", "saved source body is an error page or has invalid encoding")
                continue
            # One text assessment covers relevance, category and score.
            # A separate binary gate incorrectly discarded valid market reports;
            # repeating scoring/photo calls also consumed the collection budget.
            # Image input shrinks the available source text and is not an
            # admission requirement. Keep the article image URL for publication.
            early_assessment = call_llm_interior_assessment(
                title, content, "", item.get("URL", ""), "")
            if not early_assessment:
                # The scorer records a required LLM error. Do not translate or
                # reuse a previous target verdict after this failed review.
                item.update({"LLM判定": "", "LLM後処理": "採点失敗"})
                continue
            item["内装関連度"] = early_assessment["score"]
            item["内装判定理由"] = early_assessment.get("reason", "")
            store_exterior_assessment(item, early_assessment)
            accepted = (early_assessment["score"] >= 45
                        and early_assessment.get("category") in ("product", "trend")
                        and early_assessment.get("development_lane") != "exclude")
            item["LLM判定"] = "対象" if accepted else "非対象"
            item["外装選定基準"] = exterior_scope.POLICY_VERSION
            if not accepted:
                item["外装関連区分"] = "exclude"
        # URL健全性チェック（記事）
        if not check_url_ok(item.get("URL"), is_image=False):
            item["HTML取得"] = "×"
        # 画像の健全性チェック
        if not is_missing_url(item.get("画像URL")):
            if not check_url_ok(item.get("画像URL"), is_image=True):
                # 社内プロキシや一時的な回線障害で既存画像URLを失わない。
                print(f"  [IMAGE_CHECK_WARN] 既存画像URLを保持: {str(item.get('画像URL'))[:120]}")
        # まだ news.google.com のままなら無効として空欄
        if source == "GoogleNews" and isinstance(item.get("URL"), str) and "news.google.com" in item.get("URL"):
            item["HTML取得"] = "×"
            item["URL"] = ""
            item["画像URL"] = ""
        content_is_full_article = False
        # A relevance verdict from a bare RSS stub (title-only aggregator
        # duplicates commonly have no real snippet) is unreliable; fetch the
        # full article once and re-check before discarding it as non-target.
        if (USE_LLM and EDITION.id == "interior" and not is_paper_item
                and item.get("LLM判定") == "非対象" and len(content) < 150):
            fetched = interior_evidence_source(item)
            if len(fetched) >= 150 and fetched != content:
                content = fetched
                content_is_full_article = True
                llm_relevance, _ = call_llm_classify(title, content, "", mode="relevance")
                if llm_relevance:
                    item["LLM判定"] = llm_relevance
        # LLM判定が非対象なら後処理をスキップ
        if USE_LLM and item.get("LLM判定") == "非対象":
            item["LLM後処理"] = "スキップ"
        else:
            if EDITION.id == "interior" and not is_paper_item and not content_is_full_article:
                content = interior_evidence_source(item)
            # 要約（日本語）を生成
            summary_title, summary_body = summarize_article(title, content, item.get("URL", ""), country)
            if summary_title:
                item["タイトル（日本語）"] = summary_title
            if summary_body:
                item["内容（日本語）"] = summary_body
            # 画像判定（対象のみ）
            if USE_LLM:
                if EDITION.id != "exterior":
                    _, llm_photo = call_llm_classify(title, content, item.get("画像URL", ""), mode="photo")
                    if llm_photo:
                        item["画像判定"] = llm_photo
                assessment = early_assessment or call_llm_interior_assessment(
                    title,
                    content,
                    item.get("画像URL", ""),
                    item.get("URL", ""),
                    f"{item.get('タイトル（日本語）', '')} {item.get('内容（日本語）', '')}",
                )
                if assessment:
                    item["内装関連度"] = assessment["score"]
                    item["内装判定理由"] = assessment.get("reason", "")
                    store_exterior_assessment(item, assessment)
                    if assessment.get("image_interior") is not None:
                        item["画像判定"] = "あり" if assessment.get("image_interior") else "なし"
            item["LLM後処理"] = "実施"
        if total and (idx == 1 or idx % PROGRESS_EVERY == 0 or idx == total):
            print(f"    進捗: {idx}/{total}")
        if LLM_SAVE_INTERVAL > 0 and idx % LLM_SAVE_INTERVAL == 0 and existing_df is not None and save_path:
            try:
                partial_df = pd.DataFrame(items[:idx])
                for col in OUTPUT_COLUMNS:
                    if col not in partial_df.columns:
                        partial_df[col] = ""
                partial_df = partial_df[OUTPUT_COLUMNS]
                if not existing_df.empty:
                    for col in partial_df.columns:
                        if col not in existing_df.columns:
                            existing_df[col] = ""
                    merged = pd.concat([partial_df, existing_df], ignore_index=True)
                else:
                    merged = partial_df
                save_with_hyperlinks(merged, save_path)
                print(f"    途中保存: {idx}件")
            except Exception:
                pass
    if total:
        print(f"  [{label}] 関連度・翻訳処理 完了")
        if FETCH_MISSING_IMAGES and missing_img_urls:
            print(f"    画像補完: {len(missing_img_urls)}件 並列取得開始")
            img_map = bulk_fetch_images(missing_img_urls)
            for item in items:
                if is_missing_url(item.get("画像URL")) and item.get("URL"):
                    item["画像URL"] = img_map.get(item.get("URL"), item.get("画像URL"))
            empty_after = sum(1 for it in items if is_missing_url(it.get("画像URL")))
            print(f"    画像URL未取得: {empty_after}件")
    for item in items:
        item["URL"] = normalize_article_url(item.get("URL", ""))
    return items

def enrich_existing_df(df):
    """既存データにも関連度と日本語要約を付与する"""
    if df.empty:
        return df
    if USE_LLM:
        _ensure_llm_model_loaded()
    for col, default in [
        ("関連度", ""),
        ("関連度スコア", 0.0),
        ("内装関連度", ""),
        ("内装判定理由", ""),
        ("内装関連度_原判定", ""),
        ("内装判定理由_原判定", ""),
        *((column, "") for column in EVIDENCE_COLUMNS.values()),
        ("採用根拠_状態", ""),
        ("関連キーワード", ""),
        ("タイトル（日本語）", ""),
        ("内容（日本語）", ""),
        ("画像URL", ""),
        ("HTML取得", "可能"),
        ("LLM判定", ""),
        ("画像判定", ""),
        ("LLM後処理", "")
    ]:
        if col not in df.columns:
            df[col] = default
    total = len(df)
    df_out = df.copy()
    print(f"  [既存] 関連度・翻訳再計算 {total}件 開始")
    if USE_LLM:
        print("  [既存] LLM判定: 有効")
    if LLM_ONLY:
        print("  [既存] LLM-only: URL/翻訳/画像チェックを省略")
    missing_img_urls = []
    llm_calls = 0
    for count, (row_idx, row) in enumerate(df_out.iterrows(), 1):
        title = row.get("タイトル", "")
        content = str(row.get("内容", "")).strip()
        row["内容"] = content
        score, label, hits = compute_relevance(title, content)
        row["関連度スコア"] = score
        row["関連度"] = label
        row["関連キーワード"] = ", ".join(hits)
        if "内装関連度" not in row or pd.isna(row.get("内装関連度")):
            row["内装関連度"] = ""
        if "内装判定理由" not in row or pd.isna(row.get("内装判定理由")):
            row["内装判定理由"] = ""
        if "HTML取得" not in row or pd.isna(row.get("HTML取得")):
            row["HTML取得"] = "可能"
        if "LLM判定" not in row or pd.isna(row.get("LLM判定")):
            row["LLM判定"] = ""
        if "画像判定" not in row or pd.isna(row.get("画像判定")):
            row["画像判定"] = ""
        if RESUME_LLM and str(row.get("LLM後処理")).strip() in ("実施", "スキップ"):
            df_out.loc[row_idx] = row
            if total and (count == 1 or count % PROGRESS_EVERY == 0 or count == total):
                print(f"    進捗: {count}/{total}")
            continue
        if LLM_ONLY:
            if USE_LLM:
                llm_need = False
                if pd.isna(row.get("LLM判定")) or str(row.get("LLM判定")).strip() == "":
                    llm_need = True
                if pd.isna(row.get("画像判定")) or str(row.get("画像判定")).strip() == "":
                    llm_need = True
                if llm_need:
                    llm_rel, _ = call_llm_classify(title, content, "", mode="relevance")
                    if llm_rel:
                        row["LLM判定"] = llm_rel
                    if row.get("LLM判定") == "対象":
                        _, llm_photo = call_llm_classify(title, content, row.get("画像URL", ""), mode="photo")
                        if llm_photo:
                            row["画像判定"] = llm_photo
                        assessment = call_llm_interior_assessment(
                            title,
                            content,
                            row.get("画像URL", ""),
                            row.get("URL", ""),
                            f"{row.get('タイトル（日本語）', '')} {row.get('内容（日本語）', '')}",
                        )
                        if assessment:
                            row["内装関連度"] = assessment["score"]
                            row["内装判定理由"] = assessment.get("reason", "")
                            store_exterior_assessment(row, assessment)
                            if assessment.get("image_interior") is not None:
                                row["画像判定"] = "あり" if assessment.get("image_interior") else "なし"
                        row["LLM後処理"] = "実施"
                    elif row.get("LLM判定") == "非対象":
                        row["LLM後処理"] = "スキップ"
                    llm_calls += 1
            df_out.loc[row_idx] = row
            if total and (count == 1 or count % PROGRESS_EVERY == 0 or count == total):
                print(f"    進捗: {count}/{total}")
            if USE_LLM and ENRICH_ONLY and LLM_SAVE_INTERVAL > 0 and count % LLM_SAVE_INTERVAL == 0:
                try:
                    temp_df = df_out.copy()
                    save_with_hyperlinks(temp_df, EXCEL_FILE)
                    print(f"    途中保存: {count}件")
                except Exception:
                    pass
            continue
        source = row.get("ソース", "")
        url_value = row.get("URL")
        # GoogleNewsのURLは強制的に解決を試みる
        if source == "GoogleNews" and isinstance(url_value, str) and "news.google.com" in url_value:
            resolved_pw, image_pw = resolve_with_playwright(url_value)
            if resolved_pw and is_valid_article_url(resolved_pw, allow_google_news=False):
                row["URL"] = resolved_pw
            if image_pw and is_missing_url(row.get("画像URL")):
                row["画像URL"] = image_pw
        if FETCH_MISSING_IMAGES and not (EDITION.id == "exterior" and exterior_papers.is_paper(row.get("国"))) and row.get("URL") and (
            is_missing_url(row.get("画像URL")) or is_suspicious_image_url(str(row.get("画像URL", "")))
        ):
            resolved = resolve_final_url(row.get("URL"))
            row["URL"] = resolved
            missing_img_urls.append(resolved)
            if is_missing_url(row.get("画像URL")) or is_suspicious_image_url(str(row.get("画像URL", ""))):
                resolved_pw, image_pw = resolve_with_playwright(resolved)
                if resolved_pw and is_valid_article_url(resolved_pw, allow_google_news=False):
                    row["URL"] = resolved_pw
                if image_pw and not is_suspicious_image_url(image_pw):
                    row["画像URL"] = image_pw
        # なお残る news.google.com や空欄はタイトル検索で補完
        if source == "GoogleNews" and (not row.get("URL") or (isinstance(row.get("URL"), str) and "news.google.com" in row.get("URL"))):
            guessed = search_article_url(title, row.get("国", ""))
            if guessed and is_valid_article_url(guessed, allow_google_news=False):
                row["URL"] = guessed
                if is_missing_url(row.get("画像URL")) or is_suspicious_image_url(str(row.get("画像URL", ""))):
                    guessed_image = fetch_image_from_page(guessed)
                    if guessed_image and not is_suspicious_image_url(guessed_image):
                        row["画像URL"] = guessed_image
        # Google Newsは実記事URLまで解決できたものだけを採用する。
        if source == "GoogleNews" and not is_valid_article_url(row.get("URL"), allow_google_news=False):
            row["HTML取得"] = "×"
            row["URL"] = ""
            row["画像URL"] = ""
            row["LLM判定"] = "非対象"
            row["LLM後処理"] = "スキップ"
        # URL健全性チェック（記事）
        if not check_url_ok(row.get("URL"), is_image=False):
            row["HTML取得"] = "×"
        # 画像の健全性チェック
        if not is_missing_url(row.get("画像URL")):
            if not check_url_ok(row.get("画像URL"), is_image=True):
                # 疎通失敗と恒久的なURL無効を判別できないため保持する。
                print(f"  [IMAGE_CHECK_WARN] 既存画像URLを保持: {str(row.get('画像URL'))[:120]}")
        # まだ news.google.com のままなら無効として空欄
        if source == "GoogleNews" and isinstance(row.get("URL"), str) and "news.google.com" in row.get("URL"):
            row["HTML取得"] = "×"
            row["URL"] = ""
            row["画像URL"] = ""
        row_country_raw = str(row.get("\u56fd", "")).strip()
        is_paper_row = row_country_raw in ("\u8ad6\u6587", "paper", "papers")
        if is_paper_row and EDITION.id != "exterior":
            row["LLM\u5224\u5b9a"] = "\u5bfe\u8c61"
        force_process = PROCESS_LLM_SKIPPED and str(row.get("LLM後処理")).strip() == "スキップ"
        content_is_full_article = False
        if USE_LLM and (not is_paper_row or EDITION.id == "exterior") and not force_process:
            if pd.isna(row.get("LLM判定")) or str(row.get("LLM判定")).strip() == "":
                llm_rel, _ = call_llm_classify(title, content, "", mode="relevance")
                if llm_rel:
                    row["LLM判定"] = llm_rel
                llm_calls += 1
            # A relevance verdict from a bare RSS stub (title-only aggregator
            # duplicates commonly have no real snippet) is unreliable; fetch the
            # full article once and re-check before discarding it as non-target.
            if row.get("LLM判定") == "非対象" and EDITION.id == "interior" and len(content) < 150:
                fetched = interior_evidence_source(row)
                if len(fetched) >= 150 and fetched != content:
                    content = fetched
                    row["内容"] = content
                    content_is_full_article = True
                    llm_rel, _ = call_llm_classify(title, content, "", mode="relevance")
                    if llm_rel:
                        row["LLM判定"] = llm_rel
                    llm_calls += 1
            if row.get("LLM判定") == "非対象":
                row["LLM後処理"] = "スキップ"
                df_out.loc[row_idx] = row
                if total and (count == 1 or count % PROGRESS_EVERY == 0 or count == total):
                    print(f"    進捗: {count}/{total}")
                if USE_LLM and ENRICH_ONLY and LLM_SAVE_INTERVAL > 0 and count % LLM_SAVE_INTERVAL == 0:
                    try:
                        temp_df = df_out.copy()
                        save_with_hyperlinks(temp_df, EXCEL_FILE)
                        print(f"    途中保存: {count}件")
                    except Exception:
                        pass
                continue
        if EDITION.id == "interior" and not is_paper_row and not content_is_full_article:
            content = interior_evidence_source(row)
        # 要約（日本語）を生成
        summary_title, summary_body = summarize_article(title, content, row.get("URL", ""), row.get("国", ""))
        if summary_title:
            row["タイトル（日本語）"] = summary_title
        if summary_body:
            row["内容（日本語）"] = summary_body
        # 画像判定（対象/強制処理のみ）
        if USE_LLM:
            _, llm_photo = call_llm_classify(title, content, row.get("画像URL", ""), mode="photo")
            if llm_photo:
                row["画像判定"] = llm_photo
            assessment = call_llm_interior_assessment(
                title,
                content,
                row.get("画像URL", ""),
                row.get("URL", ""),
                f"{row.get('タイトル（日本語）', '')} {row.get('内容（日本語）', '')}",
            )
            if assessment:
                row["内装関連度"] = assessment["score"]
                row["内装判定理由"] = assessment.get("reason", "")
                store_exterior_assessment(row, assessment)
                if assessment.get("image_interior") is not None:
                    row["画像判定"] = "あり" if assessment.get("image_interior") else "なし"
            llm_calls += 1
        row["LLM後処理"] = "実施"
        df_out.loc[row_idx] = row
        if total and (count == 1 or count % PROGRESS_EVERY == 0 or count == total):
            print(f"    進捗: {count}/{total}")
        if USE_LLM and ENRICH_ONLY and LLM_SAVE_INTERVAL > 0 and count % LLM_SAVE_INTERVAL == 0:
            try:
                temp_df = df_out.copy()
                save_with_hyperlinks(temp_df, EXCEL_FILE)
                print(f"    途中保存: {count}件")
            except Exception:
                pass
    print("  [既存] 関連度・翻訳再計算 完了")
    if USE_LLM:
        print(f"  [既存] LLM判定 実行件数: {llm_calls}")
    if FETCH_MISSING_IMAGES:
        if missing_img_urls:
            print(f"    画像補完: {len(missing_img_urls)}件 並列取得開始")
            img_map = bulk_fetch_images(missing_img_urls)
            for r_idx, r in df_out.iterrows():
                if is_missing_url(r.get("画像URL")) and r.get("URL"):
                    df_out.at[r_idx, "画像URL"] = img_map.get(r.get("URL"), r.get("画像URL"))
        empty_after = sum(1 for _, r in df_out.iterrows() if is_missing_url(r.get("画像URL")))
        print(f"    画像URL未取得: {empty_after}件（補完試行: {len(missing_img_urls)}件）")
    if "URL" in df_out.columns:
        df_out["URL"] = df_out["URL"].map(normalize_article_url)
    return df_out

def _main():
    global TARGET_DATES_RUN, SHEET2_RESULT
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    reassess_target_dates = "--reassess-target-dates" in sys.argv
    repair_target_dates = "--repair-target-dates" in sys.argv
    repair_sheet2_only = "--repair-sheet2-only" in sys.argv
    repair_relevance_only = "--repair-relevance-only" in sys.argv
    repair_llm_targets_only = "--repair-llm-targets-only" in sys.argv
    repair_japanese_only = "--repair-japanese-only" in sys.argv
    if "--dept" in sys.argv:
        try:
            idx = sys.argv.index("--dept")
            if len(sys.argv) > idx + 1:
                global DEPARTMENT
                DEPARTMENT = sys.argv[idx + 1]
        except Exception:
            pass
    configure_edition(DEPARTMENT)
    if reassess_target_dates and EDITION.id != "exterior":
        raise ValueError("--reassess-target-dates is available only for the exterior edition")
    SHEET2_RESULT = None
    COLLECTION_METRICS.clear()
    SOURCE_FETCH_COUNTS.update(attempted=0, succeeded=0)
    EDITION.ensure_directories()
    if EDITION.id == "exterior":
        (EDITION.runtime_dir / "collection_result.json").write_text(json.dumps({"edition_id": EDITION.id, "completed": False, "started_at": datetime.now().astimezone().isoformat()}, ensure_ascii=False), encoding="utf-8")



    today = datetime.now(JST) if EDITION.id == "exterior" else datetime.now()
    yesterday = today - timedelta(days=1)
    target_dates = []
    if "--dates" in sys.argv:
        try:
            idx = sys.argv.index("--dates")
            dates_arg = sys.argv[idx + 1]
            target_dates = [d.strip() for d in dates_arg.split(",") if d.strip()]
        except Exception:
            target_dates = []
    elif os.getenv("TARGET_DATES"):
        target_dates = [d.strip() for d in os.getenv("TARGET_DATES", "").split(",") if d.strip()]
    elif TARGET_DATE_ONLY_YESTERDAY:
        target_dates = [yesterday.strftime('%Y-%m-%d')]

    if ONLY_PAPERS_RSS and not target_dates:
        target_dates = []
    TARGET_DATES_RUN = target_dates
    collection_dates = collection_window(target_dates, EDITION.config.get("selection", {}).get("lookback_days", 7))["collection_dates"] if EDITION.id == "exterior" else target_dates
    if reassess_target_dates and not target_dates:
        raise ValueError("--reassess-target-dates requires explicit target dates")
    
    print("=" * 60)
    print(f"  {SUBJECT_NAME}ニュース収集スクリプト（検証済みRSS版）")
    print("=" * 60)
    if target_dates:
        print(f"対象日付: {', '.join(target_dates)}")
        if EDITION.id == "exterior":
            print(f"未掲載補完の収集範囲: {collection_dates[0]} ～ {collection_dates[-1]}（元公開日は維持）")
    else:
        print("対象日付: 制限なし（全期間）")
    print(f"RSSフィード: {len(RSS_FEEDS)}サイト（検証済み）")
    build_rss_feed_list()
    print(f"検索キーワード（国別）: { {country: len(edition_search_keywords(settings)) for country, settings in COUNTRY_SETTINGS.items()} }")

    # 既存データ読み込み
    df_existing = pd.DataFrame()

    if os.path.exists(EXCEL_FILE):
        df_existing = load_existing_data(EXCEL_FILE)
    elif os.path.exists(LEGACY_EXCEL_FILE):
        df_existing = load_existing_data(LEGACY_EXCEL_FILE)
    reassessment_items = []
    if (EDITION.id == "exterior" and EDITION.config.get("editorial_policy_version") == exterior_scope.POLICY_VERSION
            and not df_existing.empty and not (repair_target_dates or ENRICH_ONLY or reassess_target_dates)):
        # Re-evaluate old-policy candidates once; published issues remain protected by history.
        policy = df_existing.get("外装選定基準", pd.Series("", index=df_existing.index)).fillna("")
        dates = pd.to_datetime(df_existing.get("日付"), errors="coerce").dt.strftime("%Y-%m-%d")
        published_urls = {normalize_article_url(item["url"]) for item in published_news(EDITION.content_dir / "news_data.js")}
        stale = dates.isin(collection_dates) & policy.ne(exterior_scope.POLICY_VERSION) & ~df_existing["URL"].map(normalize_article_url).isin(published_urls)
        _, stale_items = split_exterior_reassessment(df_existing.loc[stale], collection_dates)
        df_existing = df_existing.loc[~stale].copy()
        reassessment_items.extend(stale_items)
    if reassess_target_dates:
        df_existing, reassessment_items = split_exterior_reassessment(df_existing, target_dates)
        COLLECTION_METRICS["reassessed_existing_count"] = len(reassessment_items)
        print(f"外装の指定日を新基準で再評価: 既存{len(reassessment_items)}件（既採用も再判定）")

    if not df_existing.empty:
        if ENRICH_ONLY or ENRICH_EXISTING:
            df_existing = enrich_existing_df(df_existing)
            print(f"既存データ: {len(df_existing)} 件")

    # RSS/searchをやり直さず、指定日の既存行だけをLLMで復旧する。
    if repair_target_dates:
        if df_existing.empty:
            print("既存データがありません。復旧処理を終了します。")
            return
        if not target_dates:
            raise RuntimeError("--repair-target-dates には --dates の指定が必要です。")
        date_values = pd.to_datetime(df_existing.get("日付"), errors="coerce").dt.strftime("%Y-%m-%d")
        repair_indices = df_existing.index[date_values.isin(set(target_dates))]
        if repair_relevance_only:
            total = len(repair_indices)
            changed = 0
            print(f"  [復旧] 指定日の関連判定 {total}件を確認します。")
            for count, idx in enumerate(repair_indices, 1):
                country = str(df_existing.at[idx, "国"] or "").strip()
                current = str(df_existing.at[idx, "LLM判定"] or "").strip()
                if country == "論文" and EDITION.id != "exterior":
                    df_existing.at[idx, "LLM判定"] = "対象"
                elif not current:
                    result, _ = call_llm_classify(
                        str(df_existing.at[idx, "タイトル"] or ""),
                        str(df_existing.at[idx, "内容"] or ""),
                        "",
                        mode="relevance",
                    )
                    if result:
                        df_existing.at[idx, "LLM判定"] = result
                        if result == "非対象":
                            df_existing.at[idx, "LLM後処理"] = "スキップ"
                        changed += 1
                if count == 1 or count % PROGRESS_EVERY == 0 or count == total:
                    print(f"    関連判定進捗: {count}/{total}（新規判定: {changed}）")
            for col in OUTPUT_COLUMNS:
                if col not in df_existing.columns:
                    df_existing[col] = ""
            extra_cols = [c for c in df_existing.columns if c not in OUTPUT_COLUMNS]
            save_with_hyperlinks(df_existing[OUTPUT_COLUMNS + extra_cols], EXCEL_FILE)
            print(f"\n✅ 関連判定復旧完了！ 新規判定: {changed}件")
            return
        if repair_llm_targets_only:
            llm_values = df_existing.get("LLM判定", pd.Series(dtype=str)).astype(str).str.strip()
            country_values = df_existing.get("国", pd.Series(dtype=str)).astype(str).str.strip()
            target_indices = df_existing.index[(llm_values == "対象") | (country_values == "論文")]
            repair_indices = repair_indices[repair_indices.isin(target_indices)]
        elif repair_sheet2_only:
            sheet2_path = Path(EXCEL_FILE).with_name("sheet2_llm_targets.csv")
            if not sheet2_path.exists():
                raise RuntimeError(f"Sheet2 CSVがありません: {sheet2_path}")
            sheet2_current = pd.read_csv(sheet2_path, encoding="utf-8-sig")
            target_urls = {
                str(value).strip()
                for value in sheet2_current.get("URL", pd.Series(dtype=str)).tolist()
                if str(value).strip()
            }
            sheet2_indices = df_existing.index[
                df_existing.get("URL", pd.Series(dtype=str)).astype(str).str.strip().isin(target_urls)
            ]
            repair_indices = repair_indices[repair_indices.isin(sheet2_indices)]
        if repair_japanese_only:
            japanese_repair_indices = df_existing.index[df_existing.apply(
                lambda row: bool(summary_language_problem(row.get("国"), row.get("タイトル（日本語）"), row.get("内容（日本語）"))), axis=1)]
            repair_indices = repair_indices[repair_indices.isin(japanese_repair_indices)]
        if len(repair_indices) == 0:
            print(f"指定日の既存データがありません: {', '.join(target_dates)}")
            return
        if repair_llm_targets_only:
            scope = "LLM対象記事"
        elif repair_sheet2_only:
            scope = "Sheet2公開候補"
        else:
            scope = "指定日の既存データ"
        if repair_japanese_only:
            scope += "の日本語未変換記事"
        print(f"  [復旧] {scope} {len(repair_indices)}件を再判定します。")
        if repair_japanese_only:
            repaired = df_existing.loc[repair_indices].copy()
            total = len(repaired)
            for count, (row_idx, row) in enumerate(repaired.iterrows(), 1):
                summary_title, summary_body = summarize_article(
                    str(row.get("タイトル", "") or ""),
                    str(row.get("内容", "") or ""),
                    str(row.get("URL", "") or ""),
                    str(row.get("国", "") or ""),
                )
                if summary_title:
                    repaired.at[row_idx, "タイトル（日本語）"] = summary_title
                if summary_body:
                    repaired.at[row_idx, "内容（日本語）"] = summary_body
                problem = summary_language_problem(row.get("国"), repaired.loc[row_idx].get("タイトル（日本語）", ""), repaired.loc[row_idx].get("内容（日本語）", ""))
                repaired.at[row_idx, "LLM後処理"] = "日本語化失敗" if problem else "補完"
                if count == 1 or count % PROGRESS_EVERY == 0 or count == total:
                    print(f"    日本語復旧進捗: {count}/{total}")
        else:
            repaired = enrich_existing_df(df_existing.loc[repair_indices].copy())
        for col in repaired.columns:
            if col not in df_existing.columns:
                df_existing[col] = ""
            df_existing.loc[repair_indices, col] = repaired.loc[repair_indices, col]
        for col in OUTPUT_COLUMNS:
            if col not in df_existing.columns:
                df_existing[col] = ""
        extra_cols = [c for c in df_existing.columns if c not in OUTPUT_COLUMNS]
        df_final = df_existing[OUTPUT_COLUMNS + extra_cols]
        save_with_hyperlinks(df_final, EXCEL_FILE)
        build_sheet2_and_csv(df_final, EXCEL_FILE, target_dates)
        print(f"\n✅ 復旧完了！ 指定日の既存 {len(repair_indices)}件を再判定しました。")
        return

    # 既存のみ再計算モード
    if ENRICH_ONLY:
        if df_existing.empty:
            print("既存データがありません。処理を終了します。")
            return
        for col in OUTPUT_COLUMNS:
            if col not in df_existing.columns:
                df_existing[col] = ""
        extra_cols = [c for c in df_existing.columns if c not in OUTPUT_COLUMNS]
        df_final = df_existing[OUTPUT_COLUMNS + extra_cols]
        try:
            save_with_hyperlinks(df_final, EXCEL_FILE)
            print(f"\n✅ 完了！ 既存 {len(df_existing)} 件を再計算し保存しました。")
            print(f"   保存先: {os.path.abspath(EXCEL_FILE)}")
            build_sheet2_and_csv(df_final, EXCEL_FILE, target_dates)
        except SummaryQuarantineError:
            raise
        except Exception as e:
            print(f"\n❌ 保存エラー: {e}")
        return

    all_results = list(reassessment_items)

    if ONLY_PAPERS_RSS:
        RSS_FEEDS[:] = [f for f in RSS_FEEDS if f.get("country") == "論文"]
    
    # 各ソースから取得
    all_results.extend(fetch_from_rss(collection_dates))
    if not ONLY_PAPERS_RSS:
        all_results.extend(fetch_from_bing_search(collection_dates))
        all_results.extend(fetch_from_duckduckgo(collection_dates))
        if ENABLE_GOOGLE_NEWS:
            all_results.extend(fetch_from_google_news(collection_dates))
        all_results.extend(fetch_from_newsapi(collection_dates))
    
    print("\n" + "=" * 60)
    print(f"全ソース合計: {len(all_results)}件")
    COLLECTION_METRICS["fetched_count"] = len(all_results) - len(reassessment_items)
    if all_results:
        src_counter = Counter([item.get("ソース", "") for item in all_results if item.get("ソース")])
        cty_counter = Counter([item.get("国", "") for item in all_results if item.get("国")])
        print(f"  取得内訳（ソース別）: {dict(src_counter)}")
        print(f"  取得内訳（国別）: {dict(cty_counter)}")
    
    # 重複除去
    print("\n=== 重複除去処理 ===")
    allowed_results = filter_sources(all_results, EDITION.id)
    print(f"  [SOURCE_EXCLUDED] {len(all_results) - len(allowed_results)}件")
    all_results = allowed_results
    unique_results, entry_duplicate_decisions = deduplicate_fetched_articles(all_results, df_existing.to_dict("records"))
    dup_by_source = Counter(item["source"] for item in entry_duplicate_decisions)
    dup_by_reason = Counter("既存URL" if item["reason"] == "normalized_url" else item["reason"]
                            for item in entry_duplicate_decisions)
    
    removed = len(all_results) - len(unique_results)
    print(f"  重複除去: {removed}件")
    if dup_by_source:
        print(f"  重複内訳（ソース別）: {dict(dup_by_source)}")
    if dup_by_reason:
        print(f"  重複理由内訳: {dict(dup_by_reason)}")
    print(f"  最終結果: {len(unique_results)}件")
    COLLECTION_METRICS["deduplicated_count"] = len(unique_results)
    COLLECTION_METRICS["duplicate_reasons"] = dict(dup_by_reason)
    COLLECTION_METRICS["entry_duplicate_decisions"] = entry_duplicate_decisions
    if unique_results:
        src_counter_final = Counter([item.get("ソース", "") for item in unique_results if item.get("ソース")])
        cty_counter_final = Counter([item.get("国", "") for item in unique_results if item.get("国")])
        print(f"  最終内訳（ソース別）: {dict(src_counter_final)}")
        print(f"  最終内訳（国別）: {dict(cty_counter_final)}")
    
    if unique_results:
        before_enrich = len(unique_results)
        if EDITION.id == "exterior":
            # Keep omitted candidates reviewable without repeating all searches.
            (EDITION.runtime_dir / "candidate_pool.json").write_text(json.dumps({
                **collection_window(target_dates, EDITION.config.get("selection", {}).get("lookback_days", 7)),
                "candidates": unique_results,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        unique_results = prefilter_results_for_enrichment(unique_results)
        if EDITION.id == "exterior":
            COLLECTION_METRICS["prefilter_skipped_count"] = before_enrich - len(unique_results)
        COLLECTION_METRICS["reviewed_count"] = len(unique_results)
        COLLECTION_METRICS["reviewed_by_country"] = dict(Counter(item.get("国", "") for item in unique_results))
        if len(unique_results) != before_enrich:
            cty_counter_prefilter = Counter([item.get("国", "") for item in unique_results if item.get("国")])
            print(f"  LLM前候補絞り込み: {before_enrich}件 -> {len(unique_results)}件")
            print(f"  LLM前内訳（国別）: {dict(cty_counter_prefilter)}")
        unique_results = enrich_results(unique_results, label="新規", existing_df=df_existing, save_path=EXCEL_FILE)
        df_new = pd.DataFrame(unique_results)
        
        for col in OUTPUT_COLUMNS:
            if col not in df_new.columns:
                df_new[col] = ""
        df_new = df_new[OUTPUT_COLUMNS]
        
        df_new["ステータス"] = "OK"
        if "HTML取得" not in df_new.columns:
            df_new["HTML取得"] = ""
        html_blank = df_new["HTML取得"].astype(str).str.strip().eq("")
        df_new.loc[html_blank, "HTML取得"] = "可能"
        
        if not df_existing.empty:
            for col in df_new.columns:
                if col not in df_existing.columns:
                    df_existing[col] = ""
            df_final = pd.concat([df_new, df_existing], ignore_index=True)
        else:
            df_final = df_new
            
        try:
            save_with_hyperlinks(df_final, EXCEL_FILE)
            print(f"\n✅ 完了！ {len(unique_results)} 件の新規記事を追加しました。")
            print(f"   URLはハイパーリンク化済み")
            print(f"   保存先: {os.path.abspath(EXCEL_FILE)}")
            build_sheet2_and_csv(df_final, EXCEL_FILE, target_dates)
        except SummaryQuarantineError:
            raise
        except Exception as e:
            print(f"\n❌ 保存エラー: {e}")
    else:
        print("\n新規記事は見つかりませんでした。")
        if not df_existing.empty:
            try:
                build_sheet2_and_csv(df_existing, EXCEL_FILE, target_dates)
            except SummaryQuarantineError:
                raise
            except Exception:
                pass
        elif EDITION.id == "exterior":
            build_sheet2_and_csv(pd.DataFrame(), EXCEL_FILE, target_dates)


def main():
    _main()
    if SHEET2_RESULT and SHEET2_RESULT.get("quarantined_count") and not SHEET2_RESULT.get("selected_count"):
        raise SummaryQuarantineError("All selected summaries are untranslated; not a valid no-news day")
    if EDITION.id != "exterior":
        return
    if SHEET2_RESULT is None:
        raise RuntimeError("Exterior collection did not produce a fresh selection CSV")
    if SOURCE_FETCH_COUNTS["attempted"] and not SOURCE_FETCH_COUNTS["succeeded"]:
        raise RuntimeError("All exterior RSS source requests failed; not a valid no-news day")
    if not SHEET2_RESULT["selected_count"] and not SOURCE_FETCH_COUNTS["succeeded"]:
        raise RuntimeError("Empty exterior selection requires a successful source collection")
    required_llm_error_count = sum(EXTERIOR_REQUIRED_LLM_ERRORS.values())
    if not SHEET2_RESULT["selected_count"] and required_llm_error_count:
        raise RuntimeError("Exterior LLM processing failed; not a valid no-news day")
    # Widespread LLM failure leaves the issue day unjudged, so only older
    # lookback articles would be published; fail instead of shipping that.
    reviewed = int(COLLECTION_METRICS.get("reviewed_count") or 0)
    if reviewed and required_llm_error_count >= max(20, reviewed):
        raise RuntimeError(f"Exterior LLM processing mostly failed ({required_llm_error_count} errors "
                           f"for {reviewed} reviewed articles); not publishing a stale issue")
    result = {
        "edition_id": EDITION.id,
        "target_dates": TARGET_DATES_RUN,
        "completed": True,
        "completed_at": datetime.now().astimezone().isoformat(),
        "source_count": SOURCE_FETCH_COUNTS["succeeded"],
        "source_attempt_count": SOURCE_FETCH_COUNTS["attempted"],
        "llm_required_errors": dict(EXTERIOR_REQUIRED_LLM_ERRORS),
        "llm_required_error_count": required_llm_error_count,
        "date_timezone": "Asia/Tokyo",
        "pipeline": dict(COLLECTION_METRICS),
        **SHEET2_RESULT,
    }
    (EDITION.runtime_dir / "collection_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    # Enable Copilot on scheduled and manual collection runs. Library imports
    # used for offline analysis do not connect to the workstation account.
    os.environ.setdefault("DAILYNEWS_SUMMARY_PROVIDER", "copilot")
    main()

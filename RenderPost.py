"""
Render Post — one file, one double-click.

Drop RenderPost.exe (or this .py) into a folder of raw D5 renders and run it.
A browser page opens. Renders are enhanced as you watch. Every prompt is
editable in the page; edit it and press Regenerate. Style notes at the top
shape every prompt. The fal key is asked for once and stored in the user's
AppData folder, never in the render folder.

Run with Python for testing:      python RenderPost.py
Demo mode (no API calls, fakes the enhancement so you can test the UI):
                                  python RenderPost.py --demo

Build the single .exe (once, on Windows, or via the GitHub Actions workflow):
    pip install -r requirements.txt
    python -m PyInstaller --onefile --noconsole --name RenderPost --collect-all fal_client --collect-all httpx --collect-all imageio_ffmpeg --collect-all mcp --add-data "web;web" --icon RenderPost.ico RenderPost.py
    -> dist\\RenderPost.exe   (no Python, no command window; log in %APPDATA%\\RenderPost\\log.txt)
"""

import io
import os
import sys
import json
import math
import re
import time
import uuid
import asyncio
import base64
import glob
import hashlib
import secrets
import shutil
import socket
import threading
import traceback
import webbrowser
import urllib.parse
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from prompts import (
    BASE_BRIEF, MOTION_BRIEF, CHARACTER_BRIEF, CHARACTER_T2I, TAKE_CHARACTER,
    MOTION_CHARACTER, ENERGY, ANGLES_BRIEF, MULTISHOT_BRIEF, TAKE_BRIEF,
    CHARACTER_AUTO_PLACEMENT, CHARACTER_NOTE_BOTH, CHARACTER_NOTE_CARD_ONLY,
)

APP_NAME = "RenderPost"
APP_VERSION = "1.14.0"
# Optional: where the exe checks for a newer release. Point this at your GitHub repo's
# latest-release API and the header shows an "Update available" link when a newer tag exists.
# e.g. "https://api.github.com/repos/YOURNAME/renderpost/releases/latest"   ("" = don't check)
UPDATE_URL = "https://api.github.com/repos/achristo714/RenderPost/releases/latest"
DEMO = "--demo" in sys.argv

# GPT Image 2.5 via Higgsfield: verified per-image cost in credits (models_explore get_cost, Sep 2026),
# converted at ~$0.033/credit on the Ultimate plan — verify at your own plan tier. Flare and Sunburst cost the same.
GPT_IMAGE_HIGGSFIELD_EST = {
    "low":    {"1K": 0.0083, "2K": 0.0165, "4K": 0.0248},
    "medium": {"1K": 0.0165, "2K": 0.0330, "4K": 0.0413},
    "high":   {"1K": 0.0495, "2K": 0.0908, "4K": 0.1403},
    "xhigh":  {"1K": 0.0825, "2K": 0.1485, "4K": 0.2310},
    "max":    {"1K": 0.1650, "2K": 0.2970, "4K": 0.4950},
}
# GPT Image 2.5 via Nim.video: each quality tier is its own model id on Nim (unlike fal/Higgsfield's
# single adjustable "quality" param) — only Low/Medium/High exist, verified via Nim's own model
# catalog (runwareOpenaiGptImage25Flare/SunburstConsistency{Low,Medium,High}). Credits verified live
# (Low 3cr, Medium 6-8cr — Nim adds ~2cr/megapixel of reference images on top of the base rate, High
# 22cr) at $0.003125/credit (Nim's published Pro plan, $12.50/mo for 4000 credits — matches this
# account's own balance cap). Same number across every resolution column: Nim's own model catalog
# doesn't expose a per-resolution breakdown for this family the way it does for video models.
GPT_IMAGE_NIM_EST = {
    "low":    {"1K": 0.0094, "2K": 0.0094, "4K": 0.0094},
    "medium": {"1K": 0.025,  "2K": 0.025,  "4K": 0.025},
    "high":   {"1K": 0.0688, "2K": 0.0688, "4K": 0.0688},
}

MODELS = {
    "gpt-image-2.5-flare":    {"label": "GPT Image 2.5 Flare · OpenAI", "endpoint": "openai/gpt-image-2.5/flare/edit", "kind": "gpt", "recommended": True,
                               "hint": "fast tier · strongest at photoreal materials and people · token priced, about $0.01 to $0.40 per image by quality and size"},
    "gpt-image-2.5-sunburst": {"label": "GPT Image 2.5 Sunburst · OpenAI", "endpoint": "openai/gpt-image-2.5/sunburst/edit", "kind": "gpt", "recommended": True,
                               "hint": "precision tier · slower, same price as Flare · for demanding edits where detail must hold"},
    "nano-banana-pro": {"label": "Nano Banana Pro · Google", "endpoint": "fal-ai/nano-banana-pro/edit", "kind": "nano", "recommended": True,
                        "price": 0.15, "mult": {"1K": 1, "2K": 1, "4K": 2},
                        "hint": "deeper reasoning, tends to preserve geometry better · $0.15 per image, 4K double"},
    "nano-banana-2":   {"label": "Nano Banana 2 · Google, fast", "endpoint": "fal-ai/nano-banana-2/edit", "kind": "nano", "recommended": True,
                        "price": 0.08, "mult": {"1K": 1, "2K": 1.5, "4K": 2},
                        "hint": "fastest and cheapest, good for quick passes · $0.08 per image, 2K x1.5, 4K x2"},
    # Released 2026-10-06; verified live via fal's model catalog same day. Token-priced like GPT
    # Image (price grows with prompt/output size, not a flat per-resolution rate) — the $ figures
    # here are fal's own published representative costs for a short prompt, same caveat as every
    # other token-priced entry in this file. Output aspect ratio verified live to match the input
    # automatically via fal's own "auto" (1024x768 in, 1195x896 out — same 4:3 ratio).
    "nano-banana-2-1": {"label": "Nano Banana 2.1 · Google", "endpoint": "google/nano-banana-2.1/edit", "kind": "nano", "recommended": True,
                        "price": 0.04, "mult": {"1K": 1, "2K": 1.48, "4K": 3.35},
                        "hint": "Nano Banana 2.1 (released Oct 2026) · token-priced, roughly $0.04 at 1K up to $0.13 at 4K for a short prompt · output aspect ratio matches the input automatically · newly released: a content-filter refusal here isn't necessarily about your image — retry, or reword the prompt and re-enhance"},
    # Released on fal 2026-12-08 (google/nano-banana-3/edit). Request fields checked against fal's
    # own OpenAPI schema: it takes the same prompt/image_urls/aspect_ratio "auto"/resolution/
    # num_images/output_format fields Fal.edit already sends for "nano" models. It also offers 8K,
    # left out here because the Resolution dropdown is shared by every model (1K/2K/4K). fal bills
    # it per token at the same published rates as Nano Banana 2.1 (same $/1M input, output and
    # image tokens, same 1,120 image tokens at 1K in its sample), but publishes no per-resolution
    # table for it yet, so the estimate below reuses 2.1's ($0.040 / $0.059 / $0.134). Compare it
    # with the "usage.cost" fal returns on the first real runs and adjust if it differs.
    "nano-banana-3": {"label": "Nano Banana 3 · Google", "endpoint": "google/nano-banana-3/edit", "kind": "nano", "recommended": True,
                      "price": 0.04, "mult": {"1K": 1, "2K": 1.48, "4K": 3.35},
                      "hint": "Google's newest Nano Banana (released Dec 2026) · token-priced, estimated $0.04 at 1K up to $0.13 at 4K for a short prompt · output aspect ratio matches the input automatically · newly released: a refusal or odd result is worth a retry or a reworded prompt"},
    "gpt-image-2.5-flare-higgsfield":    {"label": "GPT Image 2.5 Flare · OpenAI", "kind": "gptres", "provider": "higgsfield", "recommended": True,
                        "higgsfield_model": "gpt_image_2_5", "variant": "flare", "price_table": GPT_IMAGE_HIGGSFIELD_EST,
                        "hint": "same OpenAI model as the fal Flare entry · quality and resolution both selectable · runs on your Higgsfield subscription credits instead of a separate fal balance · about $0.008 to $0.50 per image by quality and resolution · connect Higgsfield first"},
    "gpt-image-2.5-sunburst-higgsfield": {"label": "GPT Image 2.5 Sunburst · OpenAI", "kind": "gptres", "provider": "higgsfield", "recommended": True,
                        "higgsfield_model": "gpt_image_2_5", "variant": "sunburst", "price_table": GPT_IMAGE_HIGGSFIELD_EST,
                        "hint": "same OpenAI model as the fal Sunburst entry · quality and resolution both selectable · runs on your Higgsfield subscription credits instead of a separate fal balance · about $0.008 to $0.50 per image by quality and resolution · connect Higgsfield first"},
    "nano-banana-pro-higgsfield": {"label": "Nano Banana Pro · Google", "kind": "nano", "provider": "higgsfield", "recommended": True,
                        "higgsfield_model": "nano_banana_pro", "quality": None, "price": 0.066, "mult": {"1K": 1, "2K": 1, "4K": 2},
                        "hint": "same Google model as the fal Nano Banana Pro entry · deeper reasoning, strong text and diagrams · runs on your Higgsfield subscription credits instead of a separate fal balance · connect Higgsfield first"},
    "nano-banana-2-higgsfield":   {"label": "Nano Banana 2 · Google, fast", "kind": "nano", "provider": "higgsfield", "recommended": True,
                        "higgsfield_model": "nano_banana_2", "quality": None, "price": 0.0495, "mult": {"1K": 1, "2K": 1.333, "4K": 2},
                        "hint": "same Google model as the fal Nano Banana 2 entry · fastest and cheapest of the pair · runs on your Higgsfield subscription credits instead of a separate fal balance · connect Higgsfield first"},
    # Released 2026-10-06. "aspect_ratio_opts" here is NOT "auto" despite Higgsfield listing "auto"
    # as a valid value — verified live that this exact model FAILS outright when sent "auto" (two
    # separate attempts, with and without the field at all; both failed and were auto-refunded),
    # while an explicit ratio from its own enum succeeds every time. A real bug on Higgsfield's
    # side for this specific new model, not a RenderPost guess — the closest real ratio to the
    # source image is sent instead, via the same snap-to-nearest mechanism Nim's GPT Image family
    # already uses. 1K/2K/4K pricing (1.5/2/3 credits) confirmed with three real generations.
    "nano-banana-2-1-higgsfield": {"label": "Nano Banana 2.1 · Google", "kind": "nano", "provider": "higgsfield", "recommended": True,
                        "higgsfield_model": "nano_banana_2_1", "quality": None,
                        "aspect_ratio_opts": ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "5:4", "4:5", "21:9", "4:1", "1:4", "8:1", "1:8"],
                        "price": 0.0495, "mult": {"1K": 1, "2K": 1.333, "4K": 2},
                        "hint": "same Google model as the fal entry · its own \"auto\" aspect-ratio option fails outright on Higgsfield (verified live) — the closest real ratio to your source image is sent instead · runs on your Higgsfield subscription credits instead of a separate fal balance · newly released: an unexplained server error here can mean the request was refused — retry, or reword the prompt and re-enhance · connect Higgsfield first"},
    # Nim.video dollar estimates below: its own credit balance has no public $/credit rate exposed
    # through the MCP tools (can't preview a credit-pack purchase headlessly either), so the figure
    # used is $12.50/month for 4000 credits (Nim's own published Pro plan, confirmed live to match
    # this account's own subscriptionCredits.max of 4000) = $0.003125/credit — verify against your
    # own plan tier before trusting the dollar figure; the credit count itself is exact.
    # "aspect_ratio_opts": "auto" — verified live that both Nano Banana Edit models accept this and
    # preserve the source image's own aspect ratio directly; omitting the field entirely (as every
    # Nim image model did before this fix) makes Nim default to a flat 16:9 regardless of input.
    "nano-banana-pro-edit-nim": {"label": "Nano Banana Pro Edit · Google", "kind": "nano", "provider": "nim", "recommended": True,
                        "nim_model": "3c1b1c5b-c1d6-44a8-b986-3068820f4927", "nim_model_name": "Nano Banana Pro Edit",
                        "quality": None, "aspect_ratio_opts": "auto", "price": 0.078, "mult": {"1K": 1, "2K": 1, "4K": 1},
                        "hint": "same Google model Higgsfield also offers · best at preserving identity/character detail across edits · output aspect ratio matches the input automatically · verified live, 25 credits at 2K (about $0.08 on a $12.50/mo Nim Pro plan) · connect Nim.video first"},
    "nano-banana-2-nim": {"label": "Nano Banana 2 Edit · Google, fast", "kind": "nano", "provider": "nim", "recommended": True,
                        "nim_model": "6a648ab7-a339-40f1-a8b3-586f15512968", "nim_model_name": "Nano Banana 2 Edit",
                        "quality": None, "aspect_ratio_opts": "auto", "price": 0.0625, "mult": {"1K": 1, "2K": 1, "4K": 1},
                        "hint": "same Google model Higgsfield also offers · faster, cheaper sibling of Nano Banana Pro Edit · output aspect ratio matches the input automatically · verified live, 20 credits at 2K (about $0.06 on a $12.50/mo Nim Pro plan) · connect Nim.video first"},
    # GPT Image 2.5 Flare/Sunburst · Nim: unlike fal/Higgsfield's single adjustable "quality" param,
    # Nim bills each quality tier as its OWN model id (verified via Nim's own model catalog) — the
    # Quality dropdown has to pick a different model, not just a different request field. That's
    # what "quality_model_ids"/"quality_model_names" are for (consumed by AggregatorProvider.edit());
    # "quality_opts" restricts the dropdown itself to exactly these three real tiers (Nim has no
    # Extra-high/Max tier the way fal does). Low/Medium/High ids verified live via models_explore;
    # Medium's edit() was also run through a real generation end to end.
    # "aspect_ratio_opts": a real list, not "auto" — verified live that GPT Image 2.5 Flare/Sunburst
    # have no "auto" option and default to a flat 16:9 when requestedAspectRatio is omitted; the
    # exact computed aspect ratio is used when it's one of these, else the nearest (_nearest_ratio).
    # "kind": "gptres", not "nano" — this model has a real Quality axis (quality_model_ids above),
    # and "nano" kind's own CSS rule hides the Quality control entirely (fixed; it shipped as "nano"
    # and the selector was invisible despite being correctly populated — found while adding Nano
    # Banana 2.1 and checking every model's dropdowns were genuinely visible, not just backend-wired).
    "gpt-image-2.5-flare-nim": {"label": "GPT Image 2.5 Flare · OpenAI", "kind": "gptres", "provider": "nim", "recommended": True,
                        "nim_model": "01f73222-3ce4-4470-9352-afa375155d1a", "nim_model_name": "GPT Image 2.5 Flare",
                        "quality": None, "quality_opts": {"low": "Low", "medium": "Medium", "high": "High"},
                        "quality_model_ids": {"low": "ca70670d-8ee5-4e96-83c0-ee8546fc56ff", "medium": "01f73222-3ce4-4470-9352-afa375155d1a", "high": "ce71657f-3e7c-4243-879e-1c90eb4c6840"},
                        "quality_model_names": {"low": "GPT Image 2.5 Flare", "medium": "GPT Image 2.5 Flare", "high": "GPT Image 2.5 Flare"},
                        "aspect_ratio_opts": ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "5:4", "4:5", "2:3"],
                        "price_table": GPT_IMAGE_NIM_EST, "mult": {"1K": 1, "2K": 1, "4K": 1},
                        "hint": "same OpenAI model as the fal/Higgsfield Flare entries · Nim bills each quality tier as a separate model, so only Low/Medium/High exist here (no Extra high/Max) · output aspect ratio matches the input when it's one of Nim's nine supported ratios, else the closest one · verified live (Medium and Low both run through real generations; the High id is confirmed via Nim's own catalog, not yet run) · Nim adds a small surcharge per megapixel of reference images on top of the base rate, so the real charge varies a little by image size · connect Nim.video first"},
    "gpt-image-2.5-sunburst-nim": {"label": "GPT Image 2.5 Sunburst · OpenAI", "kind": "gptres", "provider": "nim", "recommended": True,
                        "nim_model": "1f71957b-194c-45ad-a575-82f46c12223c", "nim_model_name": "GPT Image 2.5 Sunburst",
                        "quality": None, "quality_opts": {"low": "Low", "medium": "Medium", "high": "High"},
                        "quality_model_ids": {"low": "2e448cf2-cbda-455e-8cae-36d0aa23ef36", "medium": "1f71957b-194c-45ad-a575-82f46c12223c", "high": "286c0a42-cd0d-4e5d-b2a8-e1f2b76a948c"},
                        "quality_model_names": {"low": "GPT Image 2.5 Sunburst", "medium": "GPT Image 2.5 Sunburst", "high": "GPT Image 2.5 Sunburst"},
                        "aspect_ratio_opts": ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "5:4", "4:5", "2:3"],
                        "price_table": GPT_IMAGE_NIM_EST, "mult": {"1K": 1, "2K": 1, "4K": 1},
                        "hint": "same OpenAI model as the fal/Higgsfield Sunburst entries · Nim bills each quality tier as a separate model, so only Low/Medium/High exist here (no Extra high/Max) · output aspect ratio matches the input when it's one of Nim's nine supported ratios, else the closest one · parameters and ids verified via Nim's own model catalog (same family as Flare, not individually re-run — see Flare's own note) · connect Nim.video first"},
    # Released 2026-10-06; verified live the same day. "auto" genuinely works here (unlike the same
    # model on Higgsfield, verified live via a real generation: 1024x768 in, 1195x896 out, same
    # 4:3 ratio) — confirms this is a per-provider quirk, not something true of "Nano Banana 2.1"
    # as a model in general. 1K/2K/4K pricing (16/24/32 credits) confirmed via Nim's own free
    # cost-preflight (models_explore with an explicit resolution — no generation needed to check).
    "nano-banana-2-1-nim": {"label": "Nano Banana 2.1 · Google", "kind": "nano", "provider": "nim", "recommended": True,
                        "nim_model": "1a0da9e6-6f2f-4ccf-b4db-01194db6f171", "nim_model_name": "Nano Banana 2.1",
                        "quality": None, "aspect_ratio_opts": "auto",
                        "price": 0.05, "mult": {"1K": 1, "2K": 1.5, "4K": 2},
                        "hint": "same Google model as the fal/Higgsfield entries · output aspect ratio matches the input automatically (verified live) · verified live, 16 credits at 1K (about $0.05 on a $12.50/mo Nim Pro plan) · newly released: output can drift from the prompt more than usual right now — review the result and re-enhance with a reworded prompt if needed · connect Nim.video first"},
}
RES_OPTIONS = {"1K": "1K (about 1024px)", "2K": "2K (about 2048px)", "4K": "4K (about 4096px)"}

VIDEO_R2V = "bytedance/seedance-2.5/reference-to-video"
VIDEO_MODELS = {
    "h3max":    {"label": "H3 Max · fal / MiniMax", "i2v": "minimax/h3-max/image-to-video", "recommended": True,
                 "hint": "top-ranked image-to-video, very fast, cheapest · 480p or 768p, native audio · clips are 5s or longer",
                 "res": {"480p": "480p · iterate here", "768p": "768p · final"}, "min_duration": 5,
                 "price": {"480p": 0.05, "768p": 0.08}},            # per second, fal Sep 2026 (regular rate)
    "h3turbo":  {"label": "H3 Max Turbo · fal / MiniMax", "i2v": "minimax/h3-max-turbo/image-to-video", "recommended": False,
                 "hint": "faster, lighter H3 · same controls · pricing not verified, check fal before a big batch",
                 "res": {"480p": "480p · iterate here", "768p": "768p · final"}, "min_duration": 5,
                 "price": {"480p": 0.05, "768p": 0.08}},
    "kling":    {"label": "Kling 3.0 Pro · Kuaishou", "i2v": "fal-ai/kling-video/o3/pro/image-to-video", "recommended": True,
                 "hint": "cinematic, ~1080p output, native audio, filter is generally tolerant of people in frame",
                 "res": None,
                 "price": {"audio": 0.14, "silent": 0.112}},        # per second, fal Aug 2026
    "seedance": {"label": "Seedance 2.5 · ByteDance", "i2v": "bytedance/seedance-2.5/image-to-video", "recommended": True,
                 "hint": "strong motion and the only model for single takes · strict filter: refuses frames with realistic people",
                 "res": {"480p": "480p · iterate here", "720p": "720p · final"},
                 "price": {"480p": 0.2205, "720p": 0.4730}},        # per second, fal Aug 2026
    "seedance-higgsfield": {"label": "Seedance 2.5 · ByteDance", "provider": "higgsfield", "recommended": True,
                 "higgsfield_model": "seedance_2_5", "mode": "omni_reference", "generate_audio": False,
                 "hint": "same ByteDance model as the fal entry · runs on your Higgsfield subscription credits instead of a separate fal balance · adds 1080p · connect Higgsfield first",
                 "res": {"480p": "480p · iterate here", "720p": "720p", "1080p": "1080p · final"}, "min_duration": 4,
                 "price": {"480p": 0.10, "720p": 0.23, "1080p": 0.40}},   # per second, at ~$0.033/credit on the Ultimate plan — verify at your own plan tier
    "kling3-higgsfield": {"label": "Kling 3.0 · Kuaishou", "provider": "higgsfield", "recommended": True,
                 "higgsfield_model": "kling3_0", "sound": "off", "res_param": "mode",
                 "hint": "native audio disabled for predictable pricing · runs on your Higgsfield subscription credits instead of a separate fal balance · connect Higgsfield first",
                 "res": {"std": "Standard · iterate here", "pro": "Pro · recommended", "4k": "4K · final"}, "min_duration": 4,
                 "price": {"std": 0.04125, "pro": 0.0495, "4k": 0.198}},   # per second, verified via models_explore get_cost, at ~$0.033/credit on the Ultimate plan — verify at your own plan tier
    "minimax-h3-higgsfield": {"label": "MiniMax H3 · MiniMax", "provider": "higgsfield", "recommended": True,
                 "higgsfield_model": "minimax_h3", "resolution": "2K", "char_ref_exclusive": True,
                 "hint": "multimodal keyframe/reference video at a fixed 2K, the only resolution this model offers — no selector shown because there's nothing to choose · runs on your Higgsfield subscription credits instead of a separate fal balance · connect Higgsfield first",
                 "res": None, "min_duration": 4,
                 "price": {"flat": 0.066}},   # per second, verified via models_explore get_cost, at ~$0.033/credit on the Ultimate plan — verify at your own plan tier
    "veo3-1-higgsfield": {"label": "Veo 3.1 · Google", "provider": "higgsfield", "recommended": True,
                 "higgsfield_model": "veo3_1", "res_param": "quality",
                 "hint": "ultra-realistic cinematic quality · only 4s, 6s or 8s clips · runs on your Higgsfield subscription credits instead of a separate fal balance · connect Higgsfield first",
                 "res": {"basic": "Basic · iterate here", "high": "High", "ultra": "Ultra · final"},
                 "durations": {"4": "4 s", "6": "6 s", "8": "8 s"}, "min_duration": 4,
                 "price": {"basic": 0.132, "high": 0.132, "ultra": 0.297}},   # per second, verified via models_explore get_cost, at ~$0.033/credit on the Ultimate plan — verify at your own plan tier
    # Nim.video dollar estimates: see the note above MODELS' Nim entries — $0.003125/credit, a Nim
    # Pro-plan ($12.50/mo, 4000 credits) figure confirmed to match this account's own credit balance,
    # not Nim's own stated number (it doesn't publish one through the MCP tools).
    "hailuo-2-3-fast-nim": {"label": "Hailuo 2.3 Fast · MiniMax", "provider": "nim", "recommended": True,
                 "nim_model": "a321628d-c026-4ac4-bf6c-326f62fb2e3c", "nim_model_name": "Hailuo 2.3 Fast",
                 "resolution": None,   # forbidden param for this model at the API level — verified live
                 "hint": "single reference frame, no resolution control (one fixed tier) · fixed to 6s for now — Nim also allows 10s but its credit cost wasn't confirmed · verified live, 30 credits for 6s (about $0.09 on a $12.50/mo Nim Pro plan) · connect Nim.video first",
                 "res": None, "min_duration": 6, "durations": {"6": "6 s"},
                 "price": {"flat": 0.094}},
    "seedance-2-5-nim": {"label": "Seedance 2.5 · ByteDance", "provider": "nim", "recommended": True,
                 "nim_model": "dc224f67-6752-4eaf-aa7d-10f20b810bb0", "nim_model_name": "Seedance 2.5",
                 "hint": "same ByteDance model Higgsfield also offers · real per-resolution rates confirmed live via Nim's free cost-preflight (no generation needed to check a price) · parameters verified against Nim's own live model catalog — not yet run through an actual paid generation itself (its cost even at the minimum duration was higher than this session's remaining verification budget allowed), so try one short clip yourself first · connect Nim.video first",
                 "res": {"480p": "480p · iterate here", "720p": "720p", "1080p": "1080p · final"}, "min_duration": 4,
                 "price": {"480p": 0.071875, "720p": 0.15625, "1080p": 0.328125}},   # per second, verified live via models_explore's free cost preflight (resolution param), at $0.003125/credit
    # Kling 3.0 · Nim: Standard and Pro are each their OWN model id on Nim (verified live: both
    # forbid a runtime "resolution" parameter outright) — no 4K tier the way Higgsfield's Kling
    # offers. "res_model_ids" switches the model id itself, keyed by the Resolution dropdown.
    "kling-3-0-nim": {"label": "Kling 3.0 · Kuaishou", "provider": "nim", "recommended": True,
                 "nim_model": "a278a676-48eb-4035-b9b0-2015d2fe66de", "nim_model_name": "Kling 3 Standard + Sound",
                 "resolution": None,   # forbidden param at the API level for both tiers — verified live
                 "res_model_ids": {"standard": "a278a676-48eb-4035-b9b0-2015d2fe66de", "pro": "92fe3361-dcfb-4116-ba55-ce7cdfe03f42"},
                 "res_model_names": {"standard": "Kling 3 Standard + Sound", "pro": "Kling 3 Pro + Sound"},
                 "hint": "native audio always on (Nim doesn't offer a silent Kling 3 variant) · no 4K tier the way Higgsfield's Kling 3.0 has · parameters and per-tier pricing verified via Nim's own model catalog, not yet run through an actual generation · connect Nim.video first",
                 "res": {"standard": "Standard · iterate here", "pro": "Pro · final"}, "min_duration": 3,
                 "price": {"standard": 0.140625, "pro": 0.1875}},   # per second, verified via Nim's own model catalog, at $0.003125/credit
    # MiniMax H3 · Nim: unlike Higgsfield's version (fixed 2K, nothing to choose), Nim's MiniMax H3
    # Max genuinely offers two resolutions. Its API wants exact-case "480P"/"768P" — "res_case":
    # "upper" transforms this UI's lowercase dropdown value rather than needing separate option keys.
    "minimax-h3-nim": {"label": "MiniMax H3 Max · MiniMax", "provider": "nim", "recommended": True,
                 "nim_model": "383fc57a-c289-42ec-a8ca-dd4b5c348c72", "nim_model_name": "MiniMax H3 Max",
                 "res_case": "upper",
                 "hint": "real resolution choice, unlike Higgsfield's fixed-2K MiniMax H3 · up to 9 reference images at the API level (character-reference checkbox not wired to this model yet) · parameters and per-resolution pricing verified live via Nim's free cost preflight, not yet run through an actual generation · connect Nim.video first",
                 "res": {"480p": "480p · iterate here", "768p": "768p · final"}, "min_duration": 5,
                 "price": {"480p": 0.03125, "768p": 0.05}},   # per second, verified live via models_explore's free cost preflight, at $0.003125/credit
    # Veo 3.1 · Nim: the "Fast, without audio" tier — Nim also offers a Standard tier and sound
    # variants of both (confirmed via its own catalog), each priced noticeably higher; fixed to
    # Fast/silent for now since there's no separate UI control here for that axis yet. Resolution
    # IS a real runtime parameter on this one model (unlike Kling 3.0's model-per-tier split above),
    # and its rate was confirmed flat across both tiers via Nim's free cost preflight.
    "veo-3-1-nim": {"label": "Veo 3.1 · Google", "provider": "nim", "recommended": True,
                 "nim_model": "d3c538f2-b174-4fb3-871c-893951117302", "nim_model_name": "Veo 3.1 Fast",
                 "hint": "Fast tier, no generated audio — Nim also has a Standard tier and sound variants, both pricier; fixed to Fast/silent for now · only 8s clips at the API level · per-resolution rate confirmed flat live via Nim's free cost preflight, not yet run through an actual generation · connect Nim.video first",
                 "res": {"720p": "720p · iterate here", "1080p": "1080p · final"},
                 "durations": {"8": "8 s"}, "min_duration": 8,
                 "price": {"720p": 0.046875, "1080p": 0.046875}},
}
# These two Higgsfield video models accept a character image as a second reference alongside the
# start frame (verified working in Higgsfield's own web UI); others ignore it. Clip-generation only
# (not takes, which already have their own character attachment via cfg["take_character"]).
CHAR_REFERENCE_VIDEO_MODELS = ("seedance-higgsfield", "minimax-h3-higgsfield")
VIDEO_RES = {"480p": "480p · iterate here", "720p": "720p · final"}   # take mode (Seedance)
# Optional: a JSON at this URL can add or update models without rebuilding the exe.
# Shape: {"image": {<key>: {...same fields as MODELS...}}, "video": {<key>: {...same fields as VIDEO_MODELS...}},
#         "providers": {<id>: {...see PROVIDERS below...}}}
MODEL_CATALOG_URL = "https://raw.githubusercontent.com/achristo714/RenderPost/main/models.json"   # the app setting "catalog_url" overrides it

# Aggregator connectors for image/video PRODUCTION only — prompt-writing and vision analysis always
# stay on fal. Empty by default on purpose: this app doesn't favor one aggregator. A provider is
# added by merging one into the model catalog's "providers" section (see MODEL_CATALOG_URL above,
# no rebuild needed) or pasted as a one-off "custom provider" in the app's Providers settings.
# Each entry is declarative, not code — one generic engine (AggregatorProvider) reads any of them.
# Two transport shapes:
#
#   REST — "transport": "rest_async" (submit, then poll until done) or "rest_sync" (submit returns
#   the result directly). Args available to every {placeholder}: prompt, image_url, image_urls,
#   width, height, aspect_ratio, resolution (image); prompt, image_url, image_urls, duration,
#   resolution (video).
#   {"label": "Vendor name", "transport": "rest_async", "base_url": "https://api.vendor.com",
#    "auth": {"type": "header_template", "header": "Authorization", "template": "Key {key_id}:{key_secret}",
#              "fields": ["key_id", "key_secret"]},        # or {"type": "bearer"/"oauth2", "fields": [...]}
#    "operations": {
#      "image": {"submit": {"method": "POST", "path": "/models/x/edit", "body": {"prompt": "{prompt}", "image_url": "{image_url}"}},
#                 "poll": {"path": "/requests/{request_id}/status", "id_field": "id",
#                           "status_field": "status", "done_value": "completed", "result_field": "result_url"}},
#      "video": {...same shape...}},
#    "price": {"image": 0.05, "video": {"480p": 0.05}}}     # same shape MODELS/VIDEO_MODELS price/mult already use
#
#   MCP — "transport": "mcp_http", a remote (not local/stdio) Streamable HTTP MCP server, e.g. one
#   that lets automation spend the same subscription credits as a vendor's own web app instead of a
#   separate paid API. "operations.<image|video>.steps" is an ordered list of MCP tool calls; each
#   step's extracted "output_field" can be stashed as "output_as" for later steps to reference, and
#   the LAST step's extraction is the operation's result:
#   {"label": "Vendor name", "transport": "mcp_http", "mcp_url": "https://mcp.vendor.com/mcp",
#    "auth": {"type": "oauth2", "authorize_url": "...", "token_url": "...", "scope": "...",
#              "client_id": "..."},                  # a fixed client_id, OR:
#    "auth": {"type": "oauth2", "authorize_url": "...", "token_url": "...", "scope": "...",
#              "registration_endpoint": "..."},       # Dynamic Client Registration (RFC 7591) —
#              # RenderPost registers itself fresh on every connect (no client_id needed up front;
#              # a long-cached one would go stale anyway, since the redirect_uri's port changes
#              # every launch via free_port()) and reuses the resulting client_id for token refresh.
#    "operations": {"image": {"steps": [
#      {"tool": "import_url", "arguments": {"url": "{image_url}"}, "output_as": "media_id", "output_field": "media_id"},
#      {"tool": "generate_image", "arguments": {"prompt": "{prompt}", "media_id": "{media_id}"}, "output_as": "job_id", "output_field": "id"},
#      {"tool": "wait_for_job", "arguments": {"id": "{job_id}"}, "output_field": "result_url"}
#    ]}}}
#   Needs the `mcp` pip package (requirements.txt, --collect-all mcp in build.bat/workflow),
#   imported lazily so the app runs fine without it when no mcp_http provider is connected.
#
# A model or video-model entry opts into a provider with "provider": "<id>" (default, if absent: "fal").
# Higgsfield ships built in, connected/toggled the same way a user-added provider would be — same
# entry as docs/provider-example-higgsfield.json. Artlist and Nim.video are meant to join it the
# same way once their own connection details are worked out; the engine above already supports
# any of them equally, this dict just isn't required to stay empty.
PROVIDERS = {"higgsfield": {
    "label": "Higgsfield", "transport": "mcp_http", "mcp_url": "https://mcp.higgsfield.ai/mcp",
    "auth": {"type": "oauth2", "authorize_url": "https://clerk.higgsfield.ai/oauth/authorize",
             "token_url": "https://clerk.higgsfield.ai/oauth/token",
             "registration_endpoint": "https://clerk.higgsfield.ai/oauth/register",
             "scope": "openid email offline_access", "fields": ["access_token", "refresh_token"]},
    "operations": {
        "image": {"steps": [
            {"tool": "media_import_url", "arguments": {"url": "{image_url}", "type": "image"},
             "output_as": "media_id", "output_field": "media_id"},
            {"tool": "media_import_url", "when": "character_url", "arguments": {"url": "{character_url}", "type": "image"},
             "output_as": "character_media_id", "output_field": "media_id"},
            {"tool": "generate_image_batch", "arguments": {"requests": [{"index": 0, "params": {
                "model": "{higgsfield_model}", "variant": "{variant}", "quality": "{quality}",
                "resolution": "{resolution}", "aspect_ratio": "{aspect_ratio}", "prompt": "{prompt}",
                "declined_preset_id": "{declined_preset_id}",
                "medias": [{"value": "{media_id}", "role": "image_references"},
                            {"value": "{character_media_id}", "role": "image_references", "_when": "character_media_id"}],
                "use_unlim": False}}]},
             "output_as": "job_id", "output_field": "jobs.0.job_id"},
            {"tool": "jobs_wait", "poll": True, "poll_done_field": "all_terminal",
             "poll_delay_field": "poll_after_seconds", "poll_delay": 5,
             "arguments": {"jobs": [{"index": 0, "job_id": "{job_id}"}], "timeout_seconds": 15},
             "output_field": "jobs.0.result_url"}]},
        "video": {"steps": [
            {"tool": "media_import_url", "arguments": {"url": "{image_url}", "type": "image"},
             "output_as": "media_id", "output_field": "media_id"},
            {"tool": "media_import_url", "when": "character_url", "arguments": {"url": "{character_url}", "type": "image"},
             "output_as": "character_media_id", "output_field": "media_id"},
            {"tool": "generate_video_batch", "arguments": {"requests": [{"index": 0, "params": {
                "model": "{higgsfield_model}", "mode": "{mode}", "sound": "{sound}", "quality": "{quality}",
                "duration": "{duration}", "resolution": "{resolution}", "aspect_ratio": "16:9",
                "generate_audio": "{generate_audio}", "prompt": "{prompt}",
                "declined_preset_id": "{declined_preset_id}",
                "medias": [{"value": "{media_id}", "role": "{frame_role}"},
                            {"value": "{character_media_id}", "role": "image_references", "_when": "character_media_id"}],
                "use_unlim": False}}]},
             "output_as": "job_id", "output_field": "jobs.0.job_id"},
            {"tool": "jobs_wait", "poll": True, "poll_done_field": "all_terminal",
             "poll_delay_field": "poll_after_seconds", "poll_delay": 5,
             "arguments": {"jobs": [{"index": 0, "job_id": "{job_id}"}], "timeout_seconds": 15},
             "output_field": "jobs.0.result_url"}]},
    }},
    "nim": {
    "label": "Nim.video", "transport": "mcp_http", "mcp_url": "https://mcp.nim.video/mcp",
    # Verified live (direct unauthenticated HTTP, not guessed from docs): Nim's OAuth metadata and
    # its Dynamic Client Registration response both report grant_types ["authorization_code"] only —
    # no refresh_token grant, unlike Higgsfield. "fields" reflects that: _refresh_oauth() silently
    # no-ops for this provider (self.creds never has a "refresh_token" to trade in), which is the
    # correct behavior here, not a gap — a stale/expired access_token just means reconnecting.
    # Nim's discovery metadata advertises no scope list at all, so none is requested here either.
    "auth": {"type": "oauth2", "authorize_url": "https://mcp.nim.video/mcp/authorize",
             "token_url": "https://mcp.nim.video/api/mcp/oauth/token",
             "registration_endpoint": "https://mcp.nim.video/api/mcp/oauth/register",
             "scope": "", "fields": ["access_token"]},
    "operations": {
        # Nim has no by-URL media import (verified live: a bare remote URL in "fileInputs" fails
        # with "generation_unavailable") — every reference image goes through media_upload's two-phase
        # mint-then-POST ("upload_from", see _mcp_upload_step) instead of a single import-by-URL call.
        "image": {"steps": [
            {"tool": "media_upload", "arguments": {}, "upload_from": "{image_url}",
             "output_as": "media_url", "output_field": "file_url"},
            {"tool": "media_upload", "when": "character_url", "arguments": {}, "upload_from": "{character_url}",
             "output_as": "character_media_url", "output_field": "file_url"},
            {"tool": "generate_image", "arguments": {
                "model_id": "{nim_model}", "model_name": "{nim_model_name}", "prompt": "{prompt}",
                "resolution": "{resolution_upper}", "requestedAspectRatio": "{aspect_ratio}",
                # Nim's own "fileInputs" is a flat array of plain URL strings, not Higgsfield's
                # role-tagged {value, role} objects — "_scalar" fills each item as a bare string
                # instead of a dict (see _fill_template's docstring).
                "fileInputs": [{"_scalar": "{media_url}"},
                                {"_scalar": "{character_media_url}", "_when": "character_media_url"}]},
             "output_as": "workflow_id", "output_field": "workflowId"},
            {"tool": "get_generation_status", "poll": True, "poll_done_field": "status",
             # Nim's status field reaches one of four terminal strings, not a single done flag —
             # verified live (finished/failed/cancelled/removed) — see poll_done_value-as-list above.
             "poll_done_value": ["finished", "failed", "cancelled", "removed"], "poll_delay": 5,
             "arguments": {"workflowId": "{workflow_id}"}, "output_field": "mediaUrl"}]},
        "video": {"steps": [
            {"tool": "media_upload", "arguments": {}, "upload_from": "{image_url}",
             "output_as": "media_url", "output_field": "file_url"},
            {"tool": "media_upload", "when": "character_url", "arguments": {}, "upload_from": "{character_url}",
             "output_as": "character_media_url", "output_field": "file_url"},
            {"tool": "generate_video", "arguments": {
                "model_id": "{nim_model}", "model_name": "{nim_model_name}", "prompt": "{prompt}",
                "mediaLength": "{duration_ms}", "resolution": "{resolution}",
                "fileInputs": [{"_scalar": "{media_url}"},
                                {"_scalar": "{character_media_url}", "_when": "character_media_url"}]},
             "output_as": "workflow_id", "output_field": "workflowId"},
            {"tool": "get_generation_status", "poll": True, "poll_done_field": "status",
             "poll_done_value": ["finished", "failed", "cancelled", "removed"], "poll_delay": 5,
             "arguments": {"workflowId": "{workflow_id}"}, "output_field": "mediaUrl"}]},
    }}}
PROVIDER_TRANSPORTS = ("rest_async", "rest_sync", "mcp_http")
VIDEO_DURATIONS = {"4": "4 s", "5": "5 s", "6": "6 s", "8": "8 s", "10": "10 s", "12": "12 s", "15": "15 s"}
TAKE_DURATIONS = {"8": "8 s", "10": "10 s", "15": "15 s", "20": "20 s", "30": "30 s"}
MUSIC_EXT = {".mp3", ".wav", ".m4a", ".aac"}

VARIATION_OPTIONS = {"1": "1 per image", "2": "2 per image", "4": "4 per image"}
ANGLE_OPTIONS = {"4": "4 angles", "6": "6 angles", "9": "9 angles"}
VISION_ENDPOINT = "openrouter/router/vision"
VISION_MODELS = ["openai/gpt-5.4", "google/gemini-2.5-flash"]
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
OUTPUT_DIRNAME = "enhanced"
MAX_WORKERS = 3
MAX_UPLOAD_EDGE = 3840
FAL_MAX_EDGE, FAL_MIN_PIXELS, FAL_MAX_PIXELS = 3840, 655_360, 8_294_400

SIZE_OPTIONS = {"1536": "Standard (1.5K)", "2048": "2K", "3072": "3K", "3840": "4K"}
QUALITY_OPTIONS = {"low": "Low (fast, cheap)", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Max (slow, costly)"}

DEFAULT_CONFIG = {"fal_key": "", "model": "gpt-image-2.5-flare", "quality": "medium", "long_edge": "3072",
                  "resolution": "2K", "variations": "1", "angles": "6", "style_notes": "", "review_first": True,
                  "video_model": "h3max", "video_res": "480p", "show_all_models": False, "video_duration": "5", "take_duration": "15", "video_audio": True,
                  "crossfade": "0.6", "motion_notes": "", "shots": "1", "video_frames": "[]", "energy": "calm",
                  "character_note": "", "character_desc": "", "take_character": False,
                  "providers": {}, "custom_providers": {}}   # providers: {id: {credential fields..}}; custom_providers: {id: {...PROVIDERS shape}}


# ---------------------------------------------------------------- config
def config_dir():
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


FOLDER_FILE_LOCK = threading.Lock()   # renderpost.json is read-modify-written from worker threads and the UI; serialize it
PHRASES_FILE_LOCK = threading.Lock()   # phrases.json is read-modify-written from the UI; serialize it
CONFIG_FILE_LOCK = threading.Lock()   # see update_providers_config() — config.json's own save_config() path predates this and isn't covered
FOLDER_KEYS = ("style_notes", "motion_notes", "video_frames", "character_note", "character_desc", "take_character", "spend")
LEGACY_MODELS = {"gpt-image-2": "gpt-image-2.5-flare"}     # saved config ids from older builds -> current id
# GPT Image 2.5 is token priced. Estimate per image by quality and output long edge, from fal's published
# 16:9 price rows (Sep 2026): 1920x1080, 2560x1440, midpoint to 3840x2160, 3840x2160. Flare and Sunburst cost the same.
GPT_IMAGE_EST = {
    "low":    {"1536": 0.0044, "2048": 0.0062, "3072": 0.0086, "3840": 0.0111},
    "medium": {"1536": 0.0103, "2048": 0.0143, "3072": 0.0201, "3840": 0.0260},
    "high":   {"1536": 0.0396, "2048": 0.0553, "3072": 0.0777, "3840": 0.1001},
    "xhigh":  {"1536": 0.0704, "2048": 0.0983, "3072": 0.1381, "3840": 0.1779},
    "max":    {"1536": 0.1584, "2048": 0.2211, "3072": 0.3107, "3840": 0.4003},
}


def folder_settings_path():
    return STATE.out_dir / "renderpost.json" if STATE.out_dir else None


def load_config():
    p = config_dir() / "config.json"
    cfg = dict(DEFAULT_CONFIG)
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    cfg["model"] = LEGACY_MODELS.get(cfg.get("model"), cfg.get("model"))
    for k in FOLDER_KEYS:
        cfg[k] = "" if k != "spend" else 0
    fp = folder_settings_path()
    if fp and fp.exists():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            for k in FOLDER_KEYS:
                cfg[k] = d.get(k, 0) if k == "spend" else str(d.get(k, ""))
        except Exception:
            pass
    return cfg


def _atomic_write_json(path, data):
    """Write JSON without ever leaving `path` as a half-written file for a concurrent reader to
    catch mid-write. Confirmed root cause of config.json's fal_key silently going blank (twice):
    plain write_text() isn't atomic, a concurrent load_config() could read a truncated file while a
    write was in progress, json.loads() raised, load_config()'s broad except fell back to
    DEFAULT_CONFIG's blank fal_key, and whichever save_config() call used that snapshot wrote the
    blank key straight back to disk. os.replace() is atomic on both Windows and POSIX — a reader of
    `path` always sees either the complete old file or the complete new one, never a partial one."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    # os.replace() can transiently fail on Windows ("Access is denied") if something else briefly
    # has the destination handle open (observed under heavy concurrent writes in testing) — retry
    # rather than let one save silently fail.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def save_config(cfg):
    user = {k: v for k, v in cfg.items() if k not in FOLDER_KEYS}
    with CONFIG_FILE_LOCK:
        _atomic_write_json(config_dir() / "config.json", user)
    fp = folder_settings_path()
    if fp:
        with FOLDER_FILE_LOCK:
            keep = {}
            if fp.exists():
                try:
                    keep = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    pass
            keep.update({k: cfg.get(k, "") for k in FOLDER_KEYS if k != "spend"})
            _atomic_write_json(fp, keep)


def update_providers_config(mutate):
    """Change "providers" or "custom_providers" in config.json without racing save_config()'s own
    write (both now share CONFIG_FILE_LOCK and both write atomically — see _atomic_write_json).
    Locks, re-reads config.json fresh from disk, lets `mutate` change just the dict it's handed,
    writes that back. save_config() still round-trips a full cfg snapshot that can be stale by the
    time it writes (if another request changed config.json in between) — the lock and atomic write
    only rule out a torn/corrupted read, not that narrower staleness window; this function sidesteps
    it entirely for providers/custom_providers by always mutating a freshly re-read dict instead."""
    with CONFIG_FILE_LOCK:
        p = config_dir() / "config.json"
        cfg = {}
        if p.exists():
            try:
                cfg = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        mutate(cfg)
        _atomic_write_json(p, cfg)
    return cfg


def load_phrases():
    p = config_dir() / "phrases.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_phrases(phrases):
    with PHRASES_FILE_LOCK:
        (config_dir() / "phrases.json").write_text(json.dumps(phrases, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- folder
def app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(*parts):
    """Locate a bundled resource (the web/ folder) whether run from source or frozen by PyInstaller."""
    base = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)
    return base.joinpath(*parts)


def find_images(folder):
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in EXTENSIONS and not p.name.startswith(".")
    )


def pick_folder():
    here = app_dir()
    if find_images(here):
        return here
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title="Choose the folder with your renders")
        root.destroy()
        if chosen:
            return Path(chosen)
    except Exception:
        pass
    return here


# ---------------------------------------------------------------- image helpers
def prep_image(path):
    from PIL import Image
    img = Image.open(path)
    orig = img.size
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    w, h = img.size
    s = MAX_UPLOAD_EDGE / max(w, h)
    if s < 1:
        img = img.resize((int(w * s), int(h * s)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), orig


def output_size(src_w, src_h, long_edge):
    long_edge = min(int(long_edge), FAL_MAX_EDGE)
    if src_w >= src_h:
        w, h = long_edge, long_edge * src_h / src_w
    else:
        h, w = long_edge, long_edge * src_w / src_h
    px = w * h
    if px > FAL_MAX_PIXELS:
        s = (FAL_MAX_PIXELS / px) ** 0.5; w, h = w * s, h * s
    elif px < FAL_MIN_PIXELS:
        s = (FAL_MIN_PIXELS / px) ** 0.5; w, h = w * s, h * s
    snap = lambda v: max(16, int(v // 16) * 16)
    return {"width": snap(w), "height": snap(h)}


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def run_ffmpeg(args):
    import subprocess
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("ffmpeg is not available in this build, so clips can't be stitched.")
    # ffmpeg writes UTF-8 (paths included); text=True would decode it with the Windows ANSI code page
    # and crash on folder names with characters like "Á", Greek or Cyrillic letters.
    r = subprocess.run([exe, "-y", "-hide_banner", "-loglevel", "error", *args],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=900)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + (r.stderr.strip().splitlines() or ["failed"])[-1])


def make_demo_video(src, out_path, seconds=3):
    """Demo mode only: a slow push-in on the still, so the stitching path gets exercised."""
    if not src:
        raise RuntimeError("demo source missing")
    run_ffmpeg(["-loop", "1", "-i", str(src), "-t", str(seconds),
                "-vf", f"scale=1280:-2,zoompan=z='min(zoom+0.0015,1.15)':d={seconds*24}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=24,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an", str(out_path)])


def probe_video(path):
    """(width, height, duration_seconds, has_audio) via ffmpeg's own output; None if unreadable."""
    import subprocess, re
    exe = ffmpeg_exe()
    if not exe:
        return None
    r = subprocess.run([exe, "-hide_banner", "-i", str(path)], capture_output=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    d = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    wh = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr)
    w, h = (int(wh.group(1)), int(wh.group(2))) if wh else (None, None)
    return (w, h, d, "Audio:" in r.stderr)


def stitch_clips(files, out_path, crossfade=0.6, music=None, music_start=0.0):
    """Concatenate clips with crossfades (video and audio), optional music bed.
    Output size follows the largest clip (capped at 1920 wide) so mixed batches don't downsample the good ones."""
    exe = ffmpeg_exe()
    durs, has_audio, dims = [], [], []
    for f in files:
        pr = probe_video(f) or (None, None, None, False)
        w, h, d, a = pr
        durs.append(d or 5.0); has_audio.append(a); dims.append((w, h))
    best = max((d for d in dims if d[0]), key=lambda d: d[0] * d[1], default=(1280, 720))
    W, H = best
    if W > 1920:
        H = int(H * 1920 / W); W = 1920
    W, H = W - W % 2, H - H % 2
    n = len(files)
    cf = max(0.0, min(float(crossfade), min(durs) / 2 - 0.05)) if n > 1 else 0.0
    args = []
    for f in files:
        args += ["-i", str(f)]
    filt = []
    # normalise every input so xfade accepts them
    for i in range(n):
        filt.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v{i}]")
        filt.append((f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo[a{i}]") if has_audio[i]
                    else f"anullsrc=r=48000:cl=stereo,atrim=0:{durs[i]},asetpts=PTS-STARTPTS[a{i}]")
    vprev, aprev, offset = "v0", "a0", 0.0
    for i in range(1, n):
        offset += durs[i - 1] - cf
        filt.append(f"[{vprev}][v{i}]xfade=transition=fade:duration={cf}:offset={offset:.3f}[vx{i}]")
        filt.append(f"[{aprev}][a{i}]acrossfade=d={max(cf, 0.01)}:c1=tri:c2=tri[ax{i}]")
        vprev, aprev = f"vx{i}", f"ax{i}"
    total = sum(durs) - cf * (n - 1)
    amap = f"[{aprev}]"
    if music:
        args += ["-ss", f"{max(0.0, float(music_start)):.3f}", "-i", str(music)]
        filt.append(f"[{n}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{total:.3f},afade=t=out:st={max(0, total-1.5):.3f}:d=1.5,volume=0.8[m]")
        filt.append(f"[{aprev}]volume=0.5[ad];[ad][m]amix=inputs=2:duration=first:dropout_transition=0[amix]")
        amap = "[amix]"
    run_ffmpeg([*args, "-filter_complex", ";".join(filt), "-map", f"[{vprev}]", "-map", amap,
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{total:.3f}", str(out_path)])
    return total


def make_compare(raw_path, out_path, folder):
    """Side-by-side before/after JPG for sharing. Raw is scaled to the output's height."""
    from PIL import Image
    folder.mkdir(exist_ok=True)
    a = Image.open(raw_path).convert("RGB"); b = Image.open(out_path).convert("RGB")
    h = b.height
    a = a.resize((int(a.width * h / a.height), h), Image.LANCZOS)
    gap = max(4, h // 200)
    sheet = Image.new("RGB", (a.width + gap + b.width, h), (19, 18, 17))
    sheet.paste(a, (0, 0)); sheet.paste(b, (a.width + gap, 0))
    if sheet.width > 4096:
        sheet = sheet.resize((4096, int(sheet.height * 4096 / sheet.width)), Image.LANCZOS)
    out = folder / (Path(out_path).stem + "_before-after.jpg")
    sheet.save(out, "JPEG", quality=92)
    return out


def image_dims(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return list(im.size)
    except Exception:
        return None


# ---------------------------------------------------------------- fal calls
def split_shots(prompt):
    """Split a 'Shot 1: ... / Shot 2: ...' prompt into per-shot prompts. Freeform text returns itself."""
    import re
    parts = re.split(r"(?:^|\n|\s)(?=Shot\s*\d+\s*:)", prompt.strip())
    shots = [re.sub(r"^Shot\s*\d+\s*:\s*", "", x).strip() for x in parts if x.strip()]
    return shots if len(shots) > 1 else [prompt.strip()]


def friendly(e, model_id=None):
    m = str(e)
    if "content_policy_violation" in m or "likenesses of real people" in m or "flagged by a content checker" in m:
        if model_id and "seedance" in model_id:
            return ("Seedance refused the input images: its content filter flags realistic people. "
                    "Use versions without people (add 'no people' to style notes and re-enhance), "
                    "or keep people small and distant.")
        # Not Seedance: don't repeat Seedance's specific "realistic people" explanation here, it's
        # specific to Seedance's own filter and was previously shown for every model by mistake.
        # Confirmed live on Nano Banana 2.1 that this isn't reliably about image content at all —
        # the same source image and a similar prompt can pass cleanly right after a refusal.
        return ("This model's content filter refused the request without saying why. This can happen "
                "inconsistently, especially on a newly released model — retry the same prompt, or "
                "reword it and re-enhance if it keeps happening.")
    if "content_policy" in m or "policy_violation" in m:
        return "The model's content filter refused this request. Reword the prompt or use different images."
    if "Server returned an error response" in m:
        # Generic fallback text from the mcp package's transport layer (mcp/client/streamable_http.py)
        # when a provider's MCP endpoint returns a non-2xx HTTP response with no parseable JSON-RPC
        # error body — the real cause never reaches this app. Confirmed live on two different causes
        # behind this exact same message: a fal-refused prompt also failing on Higgsfield with no
        # detail, and (separately) a genuinely expired Higgsfield access token (a real 401, masked by
        # this same generic text) — AggregatorProvider._call_mcp now retries once via a silent token
        # refresh before this message is ever shown, so by the time a caller sees this, that refresh
        # either wasn't applicable or didn't fix it.
        return (m + " — the provider's own server failed without giving a reason. Try reconnecting "
                "this provider in Connect providers (a quiet fix attempt already happens automatically "
                "and failed), retry, or reword the prompt and re-enhance.")
    if len(m) > 400:
        m = m[:400] + " …"
    if "401" in m:
        return "fal rejected your key. Open Change key and paste a current one."
    if "402" in m or "insufficient" in m.lower() or "balance" in m.lower():
        return "fal says your account is out of credit."
    if "429" in m:
        return "fal is rate limiting this account. Wait a minute and retry."
    if "403" in m:
        return "fal refused this request (403). The model may need to be enabled on your account."
    if "timed out" in m.lower() or "timeout" in m.lower():
        return "The request timed out. Retry; large images can take a few minutes."
    if "CERTIFICATE_VERIFY_FAILED" in m:
        return ("This PC couldn't verify the download server's security certificate. If you use a VPN, "
                "antivirus web shield or work network that inspects HTTPS, try without it, then retry.")
    return m


def install_https_trust():
    """Make every urllib request trust certifi's CA bundle as well as the system store.
    fal_client (via httpx) already verifies against certifi, so fal API calls always worked,
    but plain urllib.urlopen() on Windows trusts only the Windows root store. Windows fetches
    missing roots on demand only for its own crypto API (browsers), never for Python, so on a
    PC that hasn't seen a CDN's root yet the fal result download failed with
    CERTIFICATE_VERIFY_FAILED right after a paid enhancement succeeded. Keeping the system
    store too means corporate or antivirus roots installed in Windows still work."""
    import ssl
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception as e:
        print(f"certifi not loaded, using the system store only: {e}")
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))


def with_retry(fn, attempts=3):
    delay = 4
    for i in range(attempts):
        try:
            return fn()
        except Cancelled:
            raise
        except Exception as e:
            if i == attempts - 1 or "401" in str(e) or "402" in str(e):
                raise
            time.sleep(delay); delay *= 2


def _live_cfg(cfg, body):
    """Overlay the page's own live Model/Quality/Resolution/Variations values (when the request
    carries them) onto the loaded config, instead of trusting whatever's currently saved on disk.
    The dropdowns save via a 250ms debounced /api/config write (app.js saveConfig()); an action
    fired right after changing one of them can reach the server before that save lands, silently
    running against the OLD model/quality/resolution — confirmed live (same race class as the
    character-checkbox fix: changed the model, fired /api/angles in the same tick, and the
    resulting version was labeled with the model that was selected before the change)."""
    live = dict(cfg)
    for k in ("model", "quality", "resolution", "long_edge", "variations"):
        if k in body:
            live[k] = body[k]
    return live


def character_guidance(global_note, card_note):
    """Combine the project-wide character note with a card's own placement/pose text."""
    g, c = (global_note or "").strip(), (card_note or "").strip()
    if g and c:
        return CHARACTER_NOTE_BOTH.format(**{"global": g, "card": c})
    if g:
        return g
    if c:
        return CHARACTER_NOTE_CARD_ONLY.format(card=c)
    return CHARACTER_AUTO_PLACEMENT


class Fal:
    def __init__(self, key):
        import fal_client
        self.mod = fal_client
        self.c = fal_client.SyncClient(key=key.strip(), default_timeout=300)

    def check(self):
        """Cheapest possible call that needs auth: a 2-byte upload."""
        self.c.upload(b"ok", "text/plain", file_name="check.txt")

    def upload(self, png_bytes, name):
        return with_retry(lambda: self.c.upload(png_bytes, "image/png", file_name=name))

    def write_angles(self, image_url, n, notes="", character_url=None):
        brief = ANGLES_BRIEF.format(n=n)
        if character_url:
            brief += "\n\nA SECOND input image shows one specific person. In roughly half of the angles, include that exact person once, naturally placed, as 'the person shown in the second input image'."
        if notes.strip():
            brief += "\n\nThe client also wants:\n" + notes.strip()
        last = None
        for model in VISION_MODELS:
            try:
                def call():
                    r = self.c.subscribe(VISION_ENDPOINT, arguments={
                        "image_urls": [image_url] + ([character_url] if character_url else []), "system_prompt": brief,
                        "prompt": f"Write the {n} angle prompts for this image.",
                        "model": model, "temperature": 0.8, "max_tokens": 900})
                    lines = [l.strip().lstrip("-•0123456789. ").strip() for l in (r.get("output") or "").splitlines()]
                    lines = [l for l in lines if len(l) > 20]
                    if not lines:
                        raise RuntimeError("empty")
                    return lines[:n]
                return with_retry(call, attempts=2)
            except Exception as e:
                last = e
        raise RuntimeError(f"Could not write angle prompts ({last})")

    def write_motion(self, image_urls, notes, take=False, shots=1, energy="calm", character=False):
        brief = TAKE_BRIEF if take else (MULTISHOT_BRIEF.format(shots=shots) if int(shots) > 1 else MOTION_BRIEF)
        brief += "\n\n" + ENERGY.get(energy, ENERGY["calm"])
        if character:
            brief += "\n\n" + (TAKE_CHARACTER.format(n=len(image_urls)) if take else MOTION_CHARACTER)
        if notes.strip():
            brief += "\n\nThe client also wants:\n" + notes.strip() + "\nFold these in."
        ask = ("Write the take prompt for these stills, in order." if take else
               "Write the motion prompt for this still.")
        last = None
        for model in VISION_MODELS:
            try:
                def call():
                    r = self.c.subscribe(VISION_ENDPOINT, arguments={
                        "image_urls": image_urls, "system_prompt": brief, "prompt": ask,
                        "model": model, "temperature": 0.7, "max_tokens": 400})
                    t = (r.get("output") or "").strip().strip('"')
                    if not t:
                        raise RuntimeError("empty prompt")
                    return t
                return with_retry(call, attempts=2)
            except Exception as e:
                last = e
        raise RuntimeError(f"Could not write a motion prompt ({last})")

    def video(self, prompt, image_urls, cfg, take, cancelled=lambda: False, extra_urls=()):
        audio = bool(cfg.get("video_audio", True))
        if take:
            args = {"prompt": prompt, "image_urls": image_urls, "resolution": cfg["video_res"],
                    "duration": str(cfg["take_duration"]), "aspect_ratio": "auto",
                    "generate_audio": audio}
            endpoint = VIDEO_R2V
        elif cfg.get("video_model") not in ("kling", "seedance") and cfg.get("video_model") in VIDEO_MODELS:
            # H3 family: integer duration with a 5s floor, resolution spelled 480P / 768P
            m = VIDEO_MODELS[cfg["video_model"]]
            res = cfg["video_res"] if (m.get("res") and cfg["video_res"] in m["res"]) else (list(m["res"])[-1] if m.get("res") else None)
            dur = max(int(m.get("min_duration", 1)), int(cfg["video_duration"]))
            args = {"prompt": prompt, "image_url": image_urls[0], "duration": dur}
            if res:
                args["resolution"] = res.upper()
            endpoint = m["i2v"]
        elif cfg.get("video_model") == "kling":
            args = {"image_url": image_urls[0], "duration": str(cfg["video_duration"]),
                    "generate_audio": audio}
            shots = split_shots(prompt)
            total = int(cfg["video_duration"])
            if len(shots) > 1:
                # Each shot needs at least 3s, and the shots must add up to the chosen length so fal
                # bills what the estimate showed (3 shots of a 5s clip used to go out as 3+3+3 = 9s).
                # Extra shots merge into the last one that fits; under 6s that leaves a single shot.
                fit = max(1, total // 3)
                if len(shots) > fit:
                    shots = shots[:fit - 1] + [" ".join(shots[fit - 1:])]
            if len(shots) > 1:
                # Kling's documented multi-shot storyboard: one prompt+duration per shot, total <= 15s
                per = total // len(shots)
                durs = [per] * len(shots)
                durs[-1] = total - per * (len(shots) - 1)
                args["multi_prompt"] = [{"prompt": sp, "duration": str(d)} for sp, d in zip(shots, durs)]
                args["shot_type"] = "customize"
                args["duration"] = str(sum(durs))
            else:
                args["prompt"] = shots[0]
            endpoint = VIDEO_MODELS["kling"]["i2v"]
        else:
            args = {"prompt": prompt, "image_url": image_urls[0], "resolution": cfg["video_res"],
                    "duration": str(cfg["video_duration"]), "aspect_ratio": "auto",
                    "generate_audio": audio}
            endpoint = VIDEO_MODELS["seedance"]["i2v"]

        r = self._run(endpoint, args, cancelled, poll=2.0)
        url = (r.get("video") or {}).get("url")
        if not url:
            raise RuntimeError("The model returned no video. It may have refused the prompt; try rewording it.")
        return url

    def _run(self, endpoint, args, cancelled=lambda: False, poll=1.0):
        """Submit one paid job, wait for it, return its result. Only the submit itself and each
        individual status/result read are retried: a hiccup while waiting re-reads the SAME job
        instead of submitting (and paying for) a second one, which the old whole-job retry did."""
        handle = with_retry(lambda: self.c.submit(endpoint, arguments=args), attempts=2)
        while True:
            if cancelled():
                try:
                    handle.cancel()
                except Exception:
                    pass
                raise Cancelled()
            if isinstance(with_retry(handle.status), self.mod.Completed):
                break
            time.sleep(poll)
        return with_retry(handle.get)

    def generate_character(self, desc):
        args = {"prompt": CHARACTER_T2I.format(desc=desc.strip()), "aspect_ratio": "3:4",
                "resolution": "1K", "num_images": 1, "output_format": "png"}
        r = self._run("fal-ai/nano-banana-pro", args)
        urls = [im["url"] for im in r.get("images", [])]
        if not urls:
            raise RuntimeError("No image came back. Try a plainer description.")
        return urls[0]

    def write_prompt(self, image_url, style_notes, previous=None, character_url=None, character_note=""):
        brief = BASE_BRIEF
        if character_url:
            brief += "\n\n" + CHARACTER_BRIEF.format(note=character_note)
        if style_notes.strip():
            brief += ("\n\nThe client also wants, for every image in this set:\n" + style_notes.strip()
                      + "\nFold these into the prompt. They override the mood choice above.")
        ask = "Write the enhancement prompt for this render."
        if previous:
            ask = ("Here is the prompt used last time for this render:\n\n" + previous.strip() +
                   "\n\nRevise it so it follows the client's current notes. Keep the parts that are still "
                   "consistent with the notes and with the image. Output only the revised prompt.")
        last = None
        for model in VISION_MODELS:
            try:
                def call():
                    r = self.c.subscribe(VISION_ENDPOINT, arguments={
                        "image_urls": [image_url] + ([character_url] if character_url else []), "system_prompt": brief,
                        "prompt": ask,
                        "model": model, "temperature": 0.7, "max_tokens": 500})
                    t = (r.get("output") or "").strip().strip('"')
                    if not t:
                        raise RuntimeError("empty prompt")
                    return t
                return with_retry(call, attempts=2)
            except Exception as e:
                last = e
        raise RuntimeError(f"Could not write a prompt ({last})")

    def edit(self, image_url, prompt, cfg, src_dims, cancelled=lambda: False, extra_urls=()):
        m = MODELS[cfg["model"]]
        n = int(cfg.get("variations", "1"))
        urls = [image_url] + list(extra_urls)
        if m["kind"] == "gpt":
            args = {"prompt": prompt, "image_urls": urls, "image_size": output_size(*src_dims, cfg["long_edge"]),
                    "quality": cfg["quality"], "num_images": n, "output_format": "png"}
        else:
            args = {"prompt": prompt, "image_urls": urls, "aspect_ratio": "auto",
                    "resolution": cfg["resolution"], "num_images": n, "output_format": "png"}

        r = self._run(m["endpoint"], args, cancelled)
        urls = [im["url"] for im in r.get("images", [])]
        if not urls:
            raise RuntimeError("The model returned no image. It may have refused the prompt; try rewording it.")
        return urls

    @staticmethod
    def download(url, out_path):
        # The result is already paid for by the time this runs, so a dropped connection retries
        # instead of throwing the image away. Same User-Agent as every other outbound request.
        def fetch():
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                out_path.write_bytes(resp.read())
        with_retry(fetch)


class Cancelled(Exception):
    pass


class DemoFal:
    """Fakes the API so the UI can be tested without spending credits."""
    def upload(self, png_bytes, name=None, **kw):
        time.sleep(0.4); return "demo://" + str(name or kw.get("file_name") or "x")

    def write_angles(self, image_url, n, notes="", character_url=None):
        time.sleep(1.0)
        views = ["wide from the entrance", "reverse angle looking back", "low three-quarter across the furniture",
                 "elevated corner view", "tight detail of the best material", "through the opening into the next space",
                 "from the far wall", "centred symmetrical", "close on the window"]
        return [f"Same space as the reference image, identical architecture, materials, furniture, lighting and time of day. Camera {v}." for v in views[:int(n)]]

    def write_motion(self, image_urls, notes, take=False, shots=1, energy="calm", character=False):
        time.sleep(1.0)
        if int(shots) > 1 and not take:
            return "\n".join(f"Shot {i+1}: slow {'push-in' if i%2==0 else 'dolly'} on the space, architecture unchanged." for i in range(int(shots)))
        if take:
            return " ".join(f"Glide through the space in [Image{i+1}]," for i in range(len(image_urls))) + " one continuous steadicam take, architecture unchanged." + (f" Client notes: {notes.strip()}" if notes.strip() else "")
        return "Slow push-in toward the far wall, curtains stirring, two people talking at a table, warm lamps flicker softly. Architecture, materials and lighting stay exactly as in the still." + (f" Client notes: {notes.strip()}" if notes.strip() else "")

    def video(self, prompt, image_urls, cfg, take, cancelled=lambda: False, extra_urls=()):
        for _ in range(30):
            if cancelled():
                raise Cancelled()
            time.sleep(0.1)
        return "demo-video://" + image_urls[0]

    def generate_character(self, desc):
        time.sleep(0.8); return "demo-char://" + desc[:20]

    def write_prompt(self, image_url, style_notes, previous=None, character_url=None, character_note=""):
        time.sleep(1.2)
        if character_url:
            return "Keep the geometry exactly as rendered. The person shown in the second input image sits at the window table, relaxed, looking out. Warm late light, deeper contrast." + (f" Client notes: {style_notes.strip()}" if style_notes.strip() else "")
        if previous:
            return previous.split(" Client notes:")[0] + (f" Client notes: {style_notes.strip()}" if style_notes.strip() else "")
        return ("Keep the geometry, facade, materials, camera and composition exactly as rendered. "
                "Warm late-afternoon light from camera left, long soft shadows, light atmospheric haze "
                "in the distance, photoreal vegetation, natural pedestrians, deeper contrast in the glazing."
                + (f" Client notes: {style_notes.strip()}" if style_notes.strip() else ""))

    def edit(self, image_url, prompt, cfg, src_dims, cancelled=lambda: False, extra_urls=()):
        for _ in range(20):
            if cancelled():
                raise Cancelled()
            time.sleep(0.15)
        return [f"{image_url}#{i}" for i in range(int(cfg.get("variations", "1")))]

    def download(self, url, out_path):
        if url.startswith("demo-char://"):
            from PIL import Image, ImageDraw
            im = Image.new("RGB", (768, 1024), (200, 198, 194)); d = ImageDraw.Draw(im)
            d.ellipse((284, 180, 484, 380), fill=(120, 90, 70)); d.rounded_rectangle((250, 400, 520, 900), 60, fill=(60, 70, 90))
            im.save(out_path, "PNG"); return
        if url.startswith("demo-video://"):
            src = STATE.demo_sources.get(url[len("demo-video://"):])
            make_demo_video(src, out_path)
            return
        from PIL import Image, ImageEnhance
        src = STATE.demo_sources.get(url.split("#")[0])
        i = int(url.split("#")[-1])
        img = Image.open(src).convert("RGB") if src else Image.new("RGB", (1536, 864), (60, 55, 50))
        img.thumbnail((1536, 1536))
        img = ImageEnhance.Contrast(ImageEnhance.Color(img).enhance(1.2 + 0.3 * i)).enhance(1.15)
        img.save(out_path, "PNG")


# ---------------------------------------------------------------- aggregator providers
_TEMPLATE_SKIP = object()   # internal marker: this templated dict/list item is dropped (its "_when" arg was falsy)


def _fill_template(node, args):
    """Fill a PROVIDERS operation template. A string that's exactly one "{key}" placeholder is
    replaced with the raw arg (preserving its type, e.g. a list); a string with a placeholder mixed
    into other text is filled in as text. Dicts/lists recurse.

    A dict may carry a "_when": "<arg name>" key — if that arg is falsy/missing, the whole dict is
    dropped from its parent list instead of being filled (the key itself is stripped before
    filling). This is how an optional reference image (e.g. a character reference that may or may
    not be present) gets conditionally included in a fixed-shape list like a "medias" array, without
    the provider template needing to know whether one was actually passed.

    A dict may instead carry a "_scalar": <template> key — it's filled and returned as that bare
    value (still subject to "_when" above) rather than as a dict, for a provider whose reference
    list is a flat array of strings rather than Higgsfield's role-tagged {value, role} objects (e.g.
    Nim.video's "fileInputs": [url, url]) — "_when" alone can't conditionally drop a bare string from
    a list (there's no dict to hang the key off), so this wraps one just long enough for that check.

    A key whose filled value is exactly None is dropped from its parent dict entirely, rather than
    sent as a literal null — this is how one shared operation template (e.g. Higgsfield's "video"
    operation, reused by several different underlying models with different parameter schemas) omits
    a parameter a given model doesn't accept: the model's own catalog entry simply doesn't supply
    that template variable (a missing key reads back as None via args.get), or explicitly overrides
    it to Python None to suppress a value that would otherwise come from a shared default."""
    if isinstance(node, str):
        if node.startswith("{") and node.endswith("}") and node.count("{") == 1:
            return args.get(node[1:-1])
        try:
            return node.format(**args)
        except (KeyError, IndexError):
            return node
    if isinstance(node, dict):
        if "_when" in node:
            if not args.get(node["_when"]):
                return _TEMPLATE_SKIP
            node = {k: v for k, v in node.items() if k != "_when"}
        if "_scalar" in node:
            return _fill_template(node["_scalar"], args)
        filled = {k: _fill_template(v, args) for k, v in node.items()}
        return {k: v for k, v in filled.items() if v is not None}
    if isinstance(node, list):
        filled = (_fill_template(v, args) for v in node)
        return [v for v in filled if v is not _TEMPLATE_SKIP]
    return node


def _dig(obj, path):
    """Read a dotted field path out of a parsed JSON response — "video.url" for a nested object,
    or "images.0.url" where a segment is a numeric list index (e.g. Higgsfield's image results
    come back as an "images" array of {"url": ...} objects, not a single object)."""
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.lstrip("-").isdigit():
            i = int(part)
            cur = cur[i] if -len(cur) <= i < len(cur) else None
        else:
            return None
    return cur


def _nearest_ratio(w, h, allowed):
    """Pick the string in `allowed` (each a plain "W:H" aspect ratio) numerically closest to the
    real w/h — used when a provider's aspect ratio is a closed enum rather than accepting the exact
    computed fraction the way Higgsfield's API does (verified live: Nim's GPT Image 2.5 Flare/
    Sunburst default to a flat 16:9 when the field is simply omitted, regardless of the source
    image's own aspect — passing the nearest real enum value instead is what makes the output
    actually match, or come close to, what was fed in)."""
    target = w / h
    def val(r):
        a, b = r.split(":")
        return float(a) / float(b)
    return min(allowed, key=lambda r: abs(val(r) - target))


_MODEL_CATALOG_STRUCTURAL_KEYS = {"label", "kind", "endpoint", "i2v", "provider", "price", "mult",
                                    "hint", "recommended", "res", "min_duration", "price_table", "durations", "quality_opts"}


def _model_extra_args(model_entry):
    """Any field on a MODELS/VIDEO_MODELS catalog entry beyond the structural ones (label, price,
    provider, ...) is a provider-specific template variable — e.g. two catalog entries can route to
    the same aggregator provider but pick a different model "variant" by each declaring their own
    "variant" field, which then fills a provider template's own {variant} placeholder."""
    return {k: v for k, v in (model_entry or {}).items() if k not in _MODEL_CATALOG_STRUCTURAL_KEYS}


_PRESET_DECLINE_RE = re.compile(r"declined_preset_id=([0-9a-fA-F-]{36})")


async def _mcp_call_once(session, step, args):
    tool_args = _fill_template(step.get("arguments", {}), args)
    result = await session.call_tool(step["tool"], tool_args)
    if getattr(result, "is_error", False):
        text = "".join(getattr(c, "text", "") for c in (result.content or []))
        # Not truncated here — _mcp_run_steps searches this text for a declined_preset_id to retry
        # with, which a fixed-length cut could land past; friendly() truncates for display downstream.
        raise RuntimeError(f"MCP tool \"{step['tool']}\" failed: {text or 'no details'}")
    data = result.structured_content
    if data is None:
        text = next((c.text for c in (result.content or []) if getattr(c, "text", None)), None)
        try:
            data = json.loads(text) if text else {}
        except (TypeError, ValueError):
            data = {"text": text}
    return data


async def _mcp_upload_step(session, step, args):
    """Mint a short-lived upload slot via an MCP tool (Nim.video's media_upload — called with
    whatever "arguments" the step declares, typically none), then push the actual file bytes to
    that slot as a plain multipart/form-data HTTP POST — not a second MCP tool call. Confirmed
    live that Nim has no by-URL import tool at all (a bare remote URL in "fileInputs" fails with
    "generation_unavailable") and that media_upload's returned URL already carries its own
    short-lived auth token in the query string, so no extra header is sent on the POST."""
    mint = await _mcp_call_once(session, step, args)
    upload_url = _dig(mint, step.get("upload_url_field", "upload_url"))
    if not upload_url:
        raise RuntimeError(f"MCP tool \"{step['tool']}\" did not return an upload URL.")
    source = _fill_template(step["upload_from"], args)
    req = urllib.request.Request(source, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        file_bytes = r.read()
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"upload.bin\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    up_req = urllib.request.Request(upload_url, data=body, method="POST",
                                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                               "User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(up_req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


async def _mcp_run_steps(url, headers, steps, args, cancelled, progress=None):
    """Run an ordered sequence of MCP tool calls against a remote (Streamable HTTP) MCP server —
    e.g. upload an image, generate, wait for the job, fetch the result — accumulating each step's
    extracted output into `args` so later steps can reference it. Returns the last step's
    extracted value. Needs the `mcp` package; imported lazily here so the app runs fine without it
    when no mcp_http provider is connected (same convention as Fal's lazy `import fal_client`).
    Auth headers go on a dedicated httpx2 client passed to streamable_http_client — that function
    takes an http_client, not a headers dict, so this app is the one responsible for its lifecycle.

    A step with "poll": true (e.g. a long-poll status/wait tool like Higgsfield's jobs_wait, which
    only blocks up to ~15s per call and expects to be called again until done) repeats the SAME
    tool call until "poll_done_field" reads "poll_done_value" (default: true) — or, if
    "poll_done_value" is a list (e.g. Nim.video's get_generation_status, verified live to reach one
    of four terminal strings: finished/failed/cancelled/removed, not a single done flag), until it
    reads any value in that list — sleeping between attempts for however long the response's own
    "poll_delay_field" says to wait (falling back to a fixed few seconds), up to "poll_max_attempts"
    (default 60) before giving up.

    A step with "upload_from": "<template>" (e.g. Nim.video's media_upload, verified live to have no
    import-by-URL tool at all) is a two-phase upload instead of a plain tool call: the MCP tool call
    mints a short-lived upload slot, then this app itself POSTs the actual file bytes — fetched from
    the URL "upload_from" resolves to — straight to that slot as a plain multipart/form-data
    request, no MCP tool call for the byte transfer itself. See _mcp_upload_step().

    `progress` (a dict the caller keeps across retries) records each finished step and the args
    it produced. A retry resumes after the last finished step in a fresh session, so a failure
    while waiting re-polls the job already submitted instead of paying to generate it again."""
    import mcp
    import httpx2
    from mcp.client.streamable_http import streamable_http_client
    out = None
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60) as http_client,
        streamable_http_client(url, http_client=http_client) as (read, write),
        mcp.ClientSession(read, write, client_info=mcp.types.Implementation(name=APP_NAME, version=APP_VERSION)) as session,
    ):
        await session.initialize()
        if progress is None:
            progress = {}
        if "args" in progress:
            args = dict(progress["args"])
            out = progress.get("out")
        for idx, step in enumerate(steps):
            if idx < progress.get("next", 0):
                continue   # finished on an earlier attempt (e.g. the paid generate step)
            if step.get("when") and not args.get(step["when"]):
                continue   # optional step (e.g. importing a character reference that wasn't provided) — skipped entirely
            if step.get("poll"):
                done_field, done_value = step.get("poll_done_field", "done"), step.get("poll_done_value", True)
                for _attempt in range(step.get("poll_max_attempts", 60)):
                    if cancelled():
                        raise Cancelled()
                    data = await _mcp_call_once(session, step, args)
                    val = _dig(data, done_field)
                    done = (val in done_value) if isinstance(done_value, (list, tuple)) else (val == done_value)
                    if done:
                        break
                    delay = _dig(data, step.get("poll_delay_field", "")) or step.get("poll_delay", 3)
                    await asyncio.sleep(float(delay))
                else:
                    raise RuntimeError(f"MCP tool \"{step['tool']}\" never reported done after {step.get('poll_max_attempts', 60)} attempts.")
            elif step.get("upload_from"):
                if cancelled():
                    raise Cancelled()
                data = await _mcp_upload_step(session, step, args)
            else:
                if cancelled():
                    raise Cancelled()
                try:
                    data = await _mcp_call_once(session, step, args)
                except RuntimeError as e:
                    # generate_image_batch/generate_video_batch can intercept a literal submission
                    # with "a preset was recommended instead" and refuse to submit — this is Higgsfield
                    # matching the prompt against its own preset library, not a real failure, and its
                    # own error text names the exact retry: resubmit once with declined_preset_id set
                    # to force the literal request through. Verified live (Kling 3.0 Pro, 2026-10-01).
                    m = _PRESET_DECLINE_RE.search(str(e))
                    if not m:
                        raise
                    data = await _mcp_call_once(session, step, {**args, "declined_preset_id": m.group(1)})
            field = step.get("output_field")
            out = _dig(data, field) if field else data
            if step.get("output_as"):
                args[step["output_as"]] = out
            progress.update(next=idx + 1, args=dict(args), out=out)
    return out


class AggregatorProvider:
    """Generic client for one declarative PROVIDERS entry. Only implements what State needs for
    production calls — edit() and video() — never prompt-writing or vision analysis, which always
    stay on fal. One engine serves any conforming provider definition; see PROVIDERS above."""
    def __init__(self, provider_id, defn, creds):
        self.id = provider_id
        self.defn = defn
        self.creds = creds or {}

    def label(self):
        return self.defn.get("label", self.id)

    def _headers(self):
        auth = self.defn.get("auth", {})
        if auth.get("type") == "header_template":
            try:
                value = auth["template"].format(**self.creds)
            except KeyError as e:
                raise RuntimeError(f"{self.label()}: missing credential {e}.")
            return {auth.get("header", "Authorization"): value}
        if auth.get("type") in ("bearer", "oauth2"):
            return {"Authorization": f"Bearer {self.creds.get('access_token', '')}"}
        return {}

    def _refresh_oauth(self):
        """One retry after a 401: trade the stored refresh_token for a fresh access_token, silently —
        this is what keeps an oauth2 provider headless after its one-time interactive connect."""
        auth = self.defn.get("auth", {})
        if auth.get("type") != "oauth2" or not self.creds.get("refresh_token"):
            return False
        data = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.creds["refresh_token"],
                                         "client_id": self.creds.get("client_id") or auth.get("client_id", "")}).encode()
        req = urllib.request.Request(auth["token_url"], data=data, method="POST",
                                       headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": f"{APP_NAME}/{APP_VERSION}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                tok = json.loads(r.read().decode("utf-8"))
        except Exception:
            # A dead or already-rotated refresh_token (many providers' refresh tokens are single-use)
            # fails here as a plain transport error (e.g. a 400 from the token endpoint) — this is a
            # failed recovery ATTEMPT, not a new problem to report. Swallow it and return False so the
            # caller falls through to its own original, more informative error instead of this one.
            return False
        if not tok.get("access_token"):
            return False
        self.creds["access_token"] = tok["access_token"]
        self.creds["refresh_token"] = tok.get("refresh_token", self.creds["refresh_token"])
        update_providers_config(lambda c: c.setdefault("providers", {}).__setitem__(self.id, self.creds))
        return True

    def _request(self, method, url, body=None, _retried=False):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"User-Agent": f"{APP_NAME}/{APP_VERSION}", **self._headers()}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and not _retried and self._refresh_oauth():
                return self._request(method, url, body, _retried=True)
            raise
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _call(self, op, args, cancelled=lambda: False):
        op_def = (self.defn.get("operations") or {}).get(op)
        if not op_def:
            raise RuntimeError(f"{self.label()} has no {op} operation configured.")
        if self.defn.get("transport") == "mcp_http":
            return self._call_mcp(op_def, args, cancelled)
        return self._call_rest(op_def, args, cancelled)

    def _call_mcp(self, op_def, args, cancelled, _retried=False, _progress=None):
        steps = op_def.get("steps")
        if not steps:
            raise RuntimeError(f"{self.label()} has no steps configured for this operation.")
        # Every call opens a brand-new session (streamable_http_client + ClientSession) from scratch —
        # confirmed live that session.initialize() itself can fail transiently on an otherwise-healthy
        # connection/model/account (reproduced and ruled out independently; a retry with a fresh
        # session succeeds). Same attempts/backoff as with_retry() elsewhere, not that helper itself,
        # because the 401 check needs the unwrapped leaf exception (see below), not str(e) on the
        # TaskGroup wrapper with_retry would see.
        attempts, delay = 3, 4
        out = None
        progress = {} if _progress is None else _progress
        for i in range(attempts):
            try:
                out = asyncio.run(_mcp_run_steps(self.defn["mcp_url"], self._headers(), steps, dict(args), cancelled, progress))
                break
            except Cancelled:
                raise
            except Exception as e:
                # asyncio.TaskGroup (used internally by the mcp SDK's streamable_http_client) wraps the
                # real failure in an opaque "unhandled errors in a TaskGroup (N sub-exception)" shell —
                # str(e) on that tells the user nothing and defeats friendly()'s message matching (a 401
                # or timeout buried inside stays invisible). Unwrap to the real leaf exception so both
                # the 401-retry check below and the message that reaches the UI reflect the actual cause.
                cause = e
                while getattr(cause, "exceptions", None):
                    cause = cause.exceptions[0]
                if isinstance(cause, Cancelled):
                    # Cancel raised inside the mcp SDK's task group arrives wrapped, so the plain
                    # `except Cancelled` above never sees it; without this it retried 3 times and
                    # ended as a failure with the blank error "Higgsfield: ".
                    raise Cancelled()
                msg = str(cause)
                # Full detail to stdout (log.txt in the exe) — the message that reaches the UI is kept
                # short by design, but this class of error (a real API's exact failure reason, buried
                # under an MCP/asyncio transport wrapper) has needed the full traceback to diagnose.
                code, data = getattr(cause, "code", None), getattr(cause, "data", None)
                print(f"{self.label()} MCP call failed ({type(cause).__name__}): {msg} | code={code!r} data={data!r}", flush=True)
                traceback.print_exc()
                # "Server returned an error response" is the mcp package's own generic fallback
                # (mcp/client/streamable_http.py) for ANY non-2xx HTTP response whose body isn't a
                # parseable JSON-RPC error — it discards the real status code before this app ever
                # sees it. Confirmed live against Higgsfield with a genuinely expired access token:
                # the real response was a plain 401 ({"error":"Unauthorized"}), but by the time it
                # reaches here it's indistinguishable from any other server-side failure, so the
                # "401" substring check below never matches and a real, recoverable expired token
                # was previously left unrefreshed. Treating this opaque fallback as a possible auth
                # failure too is safe even when it isn't: _refresh_oauth() itself only proceeds for
                # an oauth2 provider with a stored refresh_token, and a failed/unneeded refresh just
                # falls through to the normal retry below.
                if (("401" in msg or "unauthorized" in msg.lower() or "Server returned an error response" in msg)
                        and not _retried and self._refresh_oauth()):
                    return self._call_mcp(op_def, args, cancelled, _retried=True, _progress=progress)
                if i == attempts - 1:
                    raise RuntimeError(f"{self.label()}: {msg}") from e
                time.sleep(delay); delay *= 2
        if not out:
            raise RuntimeError(f"{self.label()} finished but returned no result.")
        return out

    def _call_rest(self, op_def, args, cancelled=lambda: False):
        submit = op_def["submit"]
        body = _fill_template(submit.get("body", {}), args)
        url = self.defn["base_url"].rstrip("/") + submit["path"].format(**args)
        result = with_retry(lambda: self._request(submit.get("method", "POST"), url, body), attempts=2)
        poll = op_def.get("poll")
        if not poll:
            out = _dig(result, op_def.get("result_field", "result_url"))
            if not out:
                raise RuntimeError(f"{self.label()} returned no result.")
            return out
        req_id = _dig(result, poll.get("id_field", "id"))
        if not req_id:
            raise RuntimeError(f"{self.label()} submitted the job but returned no request id.")
        poll_url = self.defn["base_url"].rstrip("/") + poll["path"].format(request_id=req_id)
        status_field, done_value, result_field = poll.get("status_field", "status"), poll.get("done_value", "completed"), poll.get("result_field", "result_url")
        while True:
            if cancelled():
                raise Cancelled()
            pr = with_retry(lambda: self._request("GET", poll_url), attempts=2)
            status = _dig(pr, status_field)
            if status == done_value:
                out = _dig(pr, result_field)
                if not out:
                    raise RuntimeError(f"{self.label()} finished but returned no result.")
                return out
            if status in ("failed", "error", "cancelled"):
                raise RuntimeError(f"{self.label()} reported the job {status}.")
            time.sleep(2.0)

    def edit(self, image_url, prompt, cfg, src_dims, cancelled=lambda: False, extra_urls=()):
        w, h = src_dims
        g = math.gcd(int(w), int(h)) or 1
        # _model_extra is spread last so a catalog entry's own declared value (including an explicit
        # None, dropped by _fill_template) can override a live-cfg default below it — e.g. suppressing
        # "quality" for a model that has no such parameter, regardless of what the UI's quality
        # selector currently shows (it's hidden, but cfg still holds its last value).
        extra = cfg.get("_model_extra", {})
        args = {"prompt": prompt, "image_url": image_url, "image_urls": [image_url] + list(extra_urls),
                "character_url": extra_urls[0] if extra_urls else "",
                "width": w, "height": h, "aspect_ratio": f"{int(w)//g}:{int(h)//g}",
                "resolution": str(cfg.get("resolution", "")).lower(),
                # Same value, original case ("1K"/"2K"/"4K") — Higgsfield's API wants it lowercased
                # (above), but Nim.video's allowedValues are exact-case "1K"/"2K"/"4K"; verified live.
                "resolution_upper": cfg.get("resolution", ""), "quality": cfg.get("quality", ""),
                **extra}
        # A model whose quality tiers are each a separate provider-side model id rather than fal/
        # Higgsfield's single adjustable "quality" parameter (verified live: Nim's GPT Image 2.5
        # Flare/Sunburst) declares "quality_model_ids"/"quality_model_names" ({quality: id/name})
        # to switch which underlying model this call actually hits, keyed by the UI's live Quality
        # selection — the catalog's own "quality" dict (consumed by the frontend) restricts that
        # selector to exactly the tiers this map covers.
        qmap = extra.get("quality_model_ids")
        if qmap and cfg.get("quality") in qmap:
            args["nim_model"] = qmap[cfg["quality"]]
            args["nim_model_name"] = (extra.get("quality_model_names") or {}).get(cfg["quality"], args.get("nim_model_name"))
        # Some providers' aspect ratio is a closed enum per model, not an arbitrary fraction the way
        # Higgsfield's shared template generally accepts — verified live: Nim's GPT Image 2.5 Flare/
        # Sunburst default to a flat 16:9 whenever this field is simply omitted; Higgsfield's own
        # Nano Banana 2.1 outright FAILS when sent "auto" specifically (a real bug on their side,
        # confirmed by retrying the identical request with an explicit ratio, which succeeds) despite
        # "auto" being listed in its own aspect_ratios. "aspect_ratio_opts" is either the literal
        # string "auto" (some Consistency/Edit models genuinely honor this and preserve the input's
        # own aspect directly — verified live per-model, never assumed from another model's behavior)
        # or that model's allowed list, in which case the exact computed "aspect_ratio" is used when
        # it's already one of them, else the nearest one. This overwrites "aspect_ratio" itself
        # (not a separate template var) so any provider's existing template — including Higgsfield's
        # shared one, already referencing "{aspect_ratio}" for every other model — picks it up with
        # no template change; a model that doesn't declare this keeps getting the raw computed value
        # exactly as before.
        ratios = extra.get("aspect_ratio_opts")
        if ratios == "auto":
            args["aspect_ratio"] = "auto"
        elif ratios:
            args["aspect_ratio"] = args["aspect_ratio"] if args["aspect_ratio"] in ratios else _nearest_ratio(w, h, ratios)
        return [self._call("image", args, cancelled)]

    def video(self, prompt, image_urls, cfg, take, cancelled=lambda: False, extra_urls=()):
        # See edit()'s comment: _model_extra spread last lets a catalog entry fix or suppress a
        # parameter (e.g. a model with no resolution control) regardless of the live cfg default.
        # A model whose resolution-equivalent tier isn't literally called "resolution" at the API
        # level (e.g. Kling's "mode": std/pro/4k, Veo's "quality": basic/high/ultra) declares
        # "res_param" to redirect the UI's Resolution control into that field instead.
        extra = cfg.get("_model_extra", {})
        res_key = extra.get("res_param") or "resolution"
        res_val = cfg.get("video_res", "")
        # Some providers' real API resolution strings don't match this UI's own lowercase dropdown
        # values (verified live: Nim's MiniMax H3 Max wants exact-case "480P"/"768P") — "res_case":
        # "upper" transforms the live selection's case without needing separate dropdown option
        # strings just to satisfy one provider's casing.
        if extra.get("res_case") == "upper":
            res_val = str(res_val).upper()
        # Some models (verified live: MiniMax H3) reject start_image/end_image combined with a
        # reference image ("start_image/end_image cannot be mixed with reference media") — a
        # character reference there has to replace start_image's role with image_references too,
        # not add alongside it. "char_ref_exclusive" on the catalog entry opts a model into that.
        frame_role = "image_references" if (extra_urls and extra.get("char_ref_exclusive")) else "start_image"
        duration = int(cfg.get("take_duration") if take else cfg.get("video_duration") or 0)
        args = {"prompt": prompt, "image_url": image_urls[0], "image_urls": list(image_urls),
                "duration": duration, "duration_ms": duration * 1000,   # Nim.video's "mediaLength" is milliseconds, not seconds
                res_key: res_val,
                "character_url": extra_urls[0] if extra_urls else "",
                "frame_role": frame_role,
                **extra}
        # Same idea as edit()'s "quality_model_ids", but keyed by the Resolution dropdown's value —
        # for a model whose "resolution" tier is really a separate provider-side model id with no
        # runtime resolution parameter at all (verified live: Nim's Kling 3.0 Standard/Pro both
        # forbid a "resolution" argument outright; Standard vs Pro IS the model choice).
        rmap = extra.get("res_model_ids")
        if rmap and cfg.get("video_res") in rmap:
            args["nim_model"] = rmap[cfg["video_res"]]
            args["nim_model_name"] = (extra.get("res_model_names") or {}).get(cfg["video_res"], args.get("nim_model_name"))
        return self._call("video", args, cancelled)

    def download(self, url, out_path):
        # A bare urllib request (no User-Agent at all) gets a flat 403 from Nim.video's CDN —
        # confirmed live: the exact same URL succeeds with curl (which sends its own UA) and fails
        # with plain urlopen(). Every other outbound request in this class already sends one
        # (_request(), _mcp_upload_step()); this was the one spot that didn't.
        # Retried like Fal.download: the result is already paid for when this runs.
        def fetch():
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                out_path.write_bytes(resp.read())
        with_retry(fetch)


class DemoAggregator:
    """Fakes an aggregator provider so --demo mode can exercise provider-backed models too,
    without needing real credentials. Delegates to DemoFal's own fakes."""
    def __init__(self, provider_id=None):
        self._demo = DemoFal()

    def edit(self, *a, **kw):
        return self._demo.edit(*a, **kw)

    def video(self, *a, **kw):
        return self._demo.video(*a, **kw)

    def download(self, *a, **kw):
        return self._demo.download(*a, **kw)


# ---------------------------------------------------------------- state + jobs
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.last_seen = time.time()
        self.seen_browser = False
        self.bye_at = None          # set when the page says it's closing; cleared by the next poll
        self.music_dirty = False
        self.folder = None
        self.out_dir = None
        self.items = {}          # name -> dict
        self.order = []
        self.pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
        self.active = 0
        self.demo_sources = {}
        self.fal = None
        self.video_dir = None
        self.clips = []            # list of dicts, see new_clip()
        self.clip_urls = {}        # (name,file) -> fal url of the uploaded enhanced image
        self.providers = {}        # provider id -> AggregatorProvider/DemoAggregator, lazily built
        self.claimed = set()       # output paths a running job has reserved but not written yet

    def save_result(self, gen, url, folder, pattern, start=1):
        """Download a paid result to the first free numbered name (pattern like "x_v{:02d}.png").
        The number is reserved under the lock before the download starts, so two jobs finishing
        together can't both pick the same free name and overwrite each other's file."""
        with self.lock:
            n = start
            while (folder / pattern.format(n)).exists() or (folder / pattern.format(n)) in self.claimed:
                n += 1
            out = folder / pattern.format(n)
            self.claimed.add(out)
        tmp = out.with_name(out.stem + ".tmp" + out.suffix)
        try:
            gen.download(url, tmp)
            os.replace(tmp, out)
        finally:
            with self.lock:
                self.claimed.discard(out)
            if tmp.exists():
                tmp.unlink()
        return out

    def generator_for(self, model_entry):
        """fal (default) or an aggregator client, per this model/video-model catalog entry's
        "provider" field. Only used for the two production calls (edit/video) — prompt-writing and
        vision analysis always go through self.fal directly, never through this."""
        pid = (model_entry or {}).get("provider", "fal")
        if pid == "fal":
            return self.fal
        if pid in self.providers:
            return self.providers[pid]
        if DEMO:
            client = DemoAggregator(pid)
        else:
            defn = PROVIDERS.get(pid)
            if not defn:
                raise RuntimeError(f"Unknown provider \"{pid}\". Check it's connected in Providers settings.")
            creds = load_config().get("providers", {}).get(pid)
            if not creds:
                raise RuntimeError(f"{defn.get('label', pid)} isn't connected. Connect it in Providers settings first.")
            client = AggregatorProvider(pid, defn, creds)
        self.providers[pid] = client
        return client

    def scan(self):
        meta = {}
        pj = self.out_dir / "prompts.json"
        if pj.exists():
            try:
                meta = json.loads(pj.read_text(encoding="utf-8"))
            except Exception:
                pass
        with self.lock:
            for p in find_images(self.folder):
                name = p.stem
                if name in self.items:
                    continue
                m = meta.get(name)
                if isinstance(m, str):            # old format: just a prompt
                    m = {"draft": m, "versions": []}
                m = m or {"draft": "", "versions": []}
                # versions on disk win over the json (files may have been deleted by hand)
                versions = []
                legacy = self.out_dir / f"{name}_enhanced.png"
                esc = glob.escape(name)           # a name like "View [A]" is not a glob pattern
                files = sorted(self.out_dir.glob(f"{esc}_v[0-9][0-9].png")) + sorted(self.out_dir.glob(f"{esc}_a[0-9][0-9].png"))
                if legacy.exists() and not files:
                    legacy.rename(self.out_dir / f"{name}_v01.png")
                    files = [self.out_dir / f"{name}_v01.png"]
                known = {v["file"]: v for v in m.get("versions", []) if isinstance(v, dict)}
                for f in files:
                    v = known.get(f.name, {})
                    versions.append({"file": f.name, "prompt": v.get("prompt", ""), "out_size": image_dims(f),
                                     "seconds": v.get("seconds"), "quality": v.get("quality"), "model": v.get("model"),
                                     "made": v.get("made"), "pick": bool(v.get("pick")),
                                     "angle": v.get("angle") or ("_a" in f.stem and f.stem.rsplit("_a", 1)[1].isdigit())})
                draft = m.get("draft", "") or (versions[-1]["prompt"] if versions else "")
                self.items[name] = {
                    "name": name, "source_file": p.name, "versions": versions,
                    "prompt": draft, "notes_used": m.get("notes_used", ""), "src_size": image_dims(p),
                    "status": "done" if versions else "pending", "step": "", "error": None, "url": None,
                    "character_on": bool(m.get("character_on", False)), "character_note": m.get("character_note", "") or "",
                }
                self.order.append(name)

    # ---- video
    def load_clips(self):
        cj = self.video_dir / "clips.json"
        if cj.exists():
            try:
                self.clips = [c for c in json.loads(cj.read_text(encoding="utf-8"))
                              if c.get("status") != "done" or (self.video_dir / c["file"]).exists()]
            except Exception:
                self.clips = []
        for c in self.clips:
            if c.get("status") in ("queued", "working"):
                c["status"] = "ready" if c.get("prompt") else "failed"

    def save_clips(self):
        with self.lock:
            data = [{k: v for k, v in c.items() if not k.startswith("_")} for c in self.clips]
        self.video_dir.mkdir(exist_ok=True)
        (self.video_dir / "clips.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _clip_cfg_fields(self, kind, cfg):
        """resolution/vmodel/duration/shots/char_ref derived from the current settings for a clip
        of this kind — shared by new_clip() and by /api/video/prompts' draft_for() reuse path, so a
        reused draft can't keep a stale model/resolution from whenever it was first created (e.g.
        a model that's since been removed from the catalog entirely)."""
        return {"resolution": ("1080p" if cfg.get("video_model") == "kling" else cfg["video_res"]) if kind == "clip" else cfg["video_res"],
                "vmodel": None if kind == "reel" else ("seedance" if kind == "take" else cfg.get("video_model", "seedance")),
                "duration": cfg["take_duration"] if kind == "take" else cfg["video_duration"],
                "shots": cfg.get("shots", "1") if kind == "clip" else None,
                "char_ref": False}

    def new_clip(self, kind, sources, cfg):
        cid = f"{int(time.time()*1000)}{len(self.clips):02d}"
        c = {"id": cid, "kind": kind, "sources": sources, "prompt": "", "file": None,
             "status": "queued", "step": "waiting", "error": None, "seconds": None, "made": None,
             **self._clip_cfg_fields(kind, cfg)}
        with self.lock:
            self.clips.append(c)
        return c

    def clip(self, cid):
        return next((c for c in self.clips if c["id"] == cid), None)

    def clip_set(self, cid, **kw):
        with self.lock:
            c = self.clip(cid)
            if c:
                c.update(kw)

    def character_path(self):
        p = self.out_dir / "character.png"
        return p if p.exists() else None

    def character_url(self):
        p = self.character_path()
        if not p:
            return None
        key = ("__character__", p.name + str(p.stat().st_mtime))
        if key not in self.clip_urls:
            self.clip_urls[key] = self.fal.upload(p.read_bytes(), "character.png")
            if DEMO:
                self.demo_sources[self.clip_urls[key]] = p
        return self.clip_urls[key]

    def upload_source(self, src):
        key = (src["name"], src["file"])
        if key in self.clip_urls:
            return self.clip_urls[key]
        it = self.items.get(src["name"], {})
        path = (self.folder if src["file"] == it.get("source_file") else self.out_dir) / src["file"]
        url = self.fal.upload(path.read_bytes(), src["file"])
        if DEMO:
            self.demo_sources[url] = path
        self.clip_urls[key] = url
        return url

    def _clip_job(self, cid, stage, forced_prompt, cfg):
        c = self.clip(cid)
        cancelled = lambda: bool(c.get("_cancel"))
        t0 = time.time()
        try:
            with self.lock:
                self.active += 1
            self.clip_set(cid, status="working", step="uploading")
            urls = [self.upload_source(src) for src in c["sources"]]
            take = c["kind"] == "take"
            with_char = False
            if take and cfg.get("take_character") and self.character_path():
                urls = urls + [self.character_url()]; with_char = True
            elif not take and c.get("char_ref") and self.character_path():
                # Explicit per-clip "Reference character" checkbox (Seedance 2.5 / MiniMax H3 via
                # Higgsfield only) — independent of whether the picked frame was itself generated
                # with character reference; simpler and more predictable than inferring from that.
                with_char = True
            if cancelled():
                raise Cancelled()
            if stage in ("prompt", "full") and not forced_prompt:
                self.clip_set(cid, step="writing motion prompt")
                prompt = self.fal.write_motion(urls, cfg.get("motion_notes", ""), take, cfg.get("shots", "1"), cfg.get("energy", "calm"), with_char)
                self.clip_set(cid, prompt=prompt)
                self.save_clips()
            else:
                prompt = forced_prompt or c["prompt"]
            if stage == "prompt":
                self.clip_set(cid, status="ready", step="")
                return
            if cancelled():
                raise Cancelled()
            self.clip_set(cid, prompt=prompt, step=f"generating {c['duration']}s" + ("" if c.get("vmodel") == "kling" else f" at {c['resolution']}"),
                          duration=cfg["take_duration"] if take else cfg["video_duration"])
            vmodel_entry = VIDEO_MODELS.get(c.get("vmodel") or "seedance")
            if vmodel_entry is None:
                # A clip resubmitted directly (Make again) can carry a vmodel id that's since been
                # removed from the catalog entirely (not just changed from the current selector) —
                # generator_for(None) would silently fall through to fal with a mismatched cfg and
                # crash on a fal-only field. Fail clearly instead.
                raise RuntimeError(f"This clip's video model (\"{c.get('vmodel')}\") is no longer available. Remove this clip and make a new one.")
            gen = self.generator_for(vmodel_entry)
            clip_char_url = self.character_url() if (not take and with_char and c.get("vmodel") in CHAR_REFERENCE_VIDEO_MODELS) else None
            # The clip's own model decides the call, never whatever the dropdown says now: the client
            # above was picked from c["vmodel"], and Fal.video reads cfg["video_model"], so the two
            # must agree or a draft can run (and bill) a different model than its card shows.
            vcfg = {**cfg, "_model_extra": _model_extra_args(vmodel_entry)}
            if not take and c.get("vmodel"):
                vcfg["video_model"] = c["vmodel"]
            url = gen.video(prompt, urls, vcfg, take, cancelled,
                             extra_urls=[clip_char_url] if clip_char_url else ())
            self.clip_set(cid, step="downloading")
            self.video_dir.mkdir(exist_ok=True)
            base = "take" if take else Path(c["sources"][0]["file"]).stem
            out = self.save_result(gen, url, self.video_dir, base + "_clip{:02d}.mp4")
            pr = probe_video(out)
            extra = {}
            if pr and pr[1]:
                extra = {"out_size": [pr[0], pr[1]], "resolution": f"{pr[1]}p", "duration": str(round(pr[2] or float(c["duration"]), 1))}
            # Price it at the tier it was ordered at (e.g. Kling "4k", Veo "ultra"), before the
            # measured height overwrites "resolution" for display; the measured duration still counts.
            cost = self.video_cost({**self.clip(cid), "duration": extra.get("duration", c["duration"])}, cfg)
            self.clip_set(cid, status="done", step="", file=out.name, seconds=round(time.time() - t0),
                          made=time.strftime("%Y-%m-%d %H:%M"), **extra)
            self.save_clips()
            self.add_spend(cost)
        except Cancelled:
            self.clip_set(cid, status="ready" if c.get("prompt") else "failed", step="", error=None, _cancel=False)
        except Exception as e:
            self.clip_set(cid, status="failed", step="", error=friendly(e, c.get("vmodel")))
            self.save_clips()
        finally:
            with self.lock:
                self.active -= 1

    def _angles_job(self, name, file, cfg):
        """From one finished version, make N new stills of the same space from new camera positions."""
        it = self.items[name]
        n = int(cfg.get("angles", "6"))
        cancelled = lambda: bool(it.get("_cancel"))
        t0 = time.time()
        try:
            with self.lock:
                self.active += 1
            self.set(name, status="working", step="uploading")
            src_path = self.out_dir / file
            url = self.upload_source({"name": name, "file": file})
            if cancelled():
                raise Cancelled()
            char = self.character_url() if it.get("character_on") else None
            self.set(name, step=f"planning {n} angles")
            prompts = self.fal.write_angles(url, n, cfg.get("style_notes", ""), char)
            dims = image_dims(src_path) or it["src_size"] or [1920, 1080]
            model_entry = MODELS.get(cfg["model"])
            one = dict(cfg, variations="1", _model_extra=_model_extra_args(model_entry))
            gen = self.generator_for(model_entry)
            made = []
            for i, ptxt in enumerate(prompts, 1):
                if cancelled():
                    raise Cancelled()
                self.set(name, step=f"angle {i} of {len(prompts)}")
                urls = gen.edit(url, ptxt, one, tuple(dims), cancelled, [char] if char else [])
                self.add_spend(self.image_cost(cfg, 1))          # paid as soon as it came back
                out = self.save_result(gen, urls[0], self.out_dir, name + "_a{:02d}.png")
                made.append({"file": out.name, "prompt": ptxt, "out_size": image_dims(out), "seconds": round(time.time() - t0),
                             "model": cfg["model"], "quality": cfg["quality"] if MODELS[cfg["model"]]["kind"] == "gpt" else (f'{cfg["quality"]} · {cfg["resolution"]}' if MODELS[cfg["model"]]["kind"] == "gptres" else cfg["resolution"]),
                             "made": time.strftime("%Y-%m-%d %H:%M"), "pick": False, "angle": True, "from": file})
                with self.lock:
                    it["versions"] = it["versions"] + [made[-1]]
                self.save_prompts()
            self.set(name, status="done", step="")
        except Cancelled:
            with self.lock:
                it.update(status=self._resting_status(it), step="", error=None, _cancel=False)
        except Exception as e:
            with self.lock:
                it.update(status="done" if it["versions"] else "failed", step="", error=friendly(e, cfg.get("model")))
        finally:
            with self.lock:
                self.active -= 1

    def _stitch_job(self, cid, files, crossfade, music, music_start=0.0):
        t0 = time.time()
        try:
            with self.lock:
                self.active += 1
            self.clip_set(cid, status="working", step="stitching")
            n = 1
            while (self.video_dir / f"reel_{n:02d}.mp4").exists():
                n += 1
            out = self.video_dir / f"reel_{n:02d}.mp4"
            total = stitch_clips(files, out, crossfade, music, music_start)
            pr = probe_video(out)
            self.clip_set(cid, status="done", step="", file=out.name, duration=str(round(total, 1)),
                          resolution=(f"{pr[1]}p" if pr and pr[1] else "720p"), out_size=([pr[0], pr[1]] if pr and pr[1] else None),
                          seconds=round(time.time() - t0), made=time.strftime("%Y-%m-%d %H:%M"))
            self.save_clips()
        except Exception as e:
            self.clip_set(cid, status="failed", step="", error=friendly(e))
            self.save_clips()
        finally:
            with self.lock:
                self.active -= 1

    def clips_snapshot(self):
        with self.lock:
            return [{k: v for k, v in c.items() if not k.startswith("_")} for c in self.clips]

    def save_prompts(self):
        with self.lock:
            data = {n: {"draft": it["prompt"], "notes_used": it.get("notes_used", ""), "versions": it["versions"],
                        "character_on": it.get("character_on", False), "character_note": it.get("character_note", "")} for n, it in self.items.items()}
        (self.out_dir / "prompts.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def snapshot(self):
        with self.lock:
            return [{k: v for k, v in self.items[n].items() if not k.startswith("_")} for n in self.order]

    def set(self, name, **kw):
        with self.lock:
            self.items[name].update(kw)

    def queue(self, name, stage, prompt=None, cfg=None):
        """stage: 'prompt' (write prompt only), 'enhance' (use given prompt), 'full' (both)."""
        with self.lock:
            it = self.items[name]
            if it["status"] in ("queued", "working"):
                return
            it.update(status="queued", step="waiting", error=None, _stage=stage, _cancel=False)
        self.pool.submit(self._job, name, stage, prompt, cfg)

    def cancel(self, name=None):
        with self.lock:
            names = [name] if name else list(self.items)
            for n in names:
                it = self.items.get(n)
                if it and it["status"] in ("queued", "working"):
                    it["_cancel"] = True

    def add_spend(self, amount):
        """Estimated dollars, accumulated per project in renderpost.json."""
        try:
            with FOLDER_FILE_LOCK:
                fp = folder_settings_path()
                d = json.loads(fp.read_text(encoding="utf-8")) if fp and fp.exists() else {}
                d["spend"] = round(float(d.get("spend") or 0) + float(amount), 4)
                fp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        except Exception:
            pass

    def image_cost(self, cfg, n=1):
        m = MODELS.get(cfg["model"], {})
        if m.get("price_table"):
            q = m["price_table"].get(cfg.get("quality"), {})
            return q.get(cfg.get("resolution"), 0) * n
        if m.get("price"):
            return m["price"] * (m.get("mult", {}).get(cfg.get("resolution"), 1)) * n
        q = GPT_IMAGE_EST.get(cfg.get("quality"), GPT_IMAGE_EST["high"])
        return q.get(str(cfg.get("long_edge")), q["3072"]) * n

    def video_cost(self, c, cfg):
        m = VIDEO_MODELS.get(c.get("vmodel") or "seedance", {})
        price = m.get("price", {})
        per = price.get(c.get("resolution")) or price.get("audio" if cfg.get("video_audio", True) else "silent") or (list(price.values())[0] if price else 0)
        try:
            return float(per) * float(c.get("duration") or 0)
        except (TypeError, ValueError):
            return 0.0

    def _resting_status(self, it):
        return "done" if it["versions"] else ("ready" if it["prompt"] else "pending")

    def _job(self, name, stage, forced_prompt, cfg):
        it = self.items[name]
        src = self.folder / it["source_file"]
        t0 = time.time()
        cancelled = lambda: bool(it.get("_cancel"))
        try:
            with self.lock:
                self.active += 1
            if cancelled():
                raise Cancelled()
            png, (w, h) = prep_image(src)
            self.set(name, status="working", src_size=[w, h])
            url = it.get("url")
            if not url:
                self.set(name, step="uploading")
                url = self.fal.upload(png, it["source_file"])
                self.set(name, url=url)
                if DEMO:
                    self.demo_sources[url] = src
            if cancelled():
                raise Cancelled()
            char = self.character_url() if it.get("character_on") else None
            note = character_guidance(cfg.get("character_note", ""), it.get("character_note", "")) if char else ""
            if stage in ("prompt", "full", "revise", "revise_full") and not forced_prompt:
                revising = stage.startswith("revise") and bool(it["prompt"])
                self.set(name, step="updating prompt" if revising else "writing prompt")
                prompt = self.fal.write_prompt(url, cfg["style_notes"], it["prompt"] if revising else None, char, note)
                self.set(name, prompt=prompt, notes_used=cfg["style_notes"].strip())
                self.save_prompts()
            else:
                prompt = forced_prompt or it["prompt"]
                self.set(name, notes_used=cfg["style_notes"].strip())
            if stage in ("prompt", "revise"):
                self.set(name, status="ready", step="")
                return
            if not prompt:
                raise RuntimeError("No prompt to send. Write one in the box first.")
            if cancelled():
                raise Cancelled()
            self.set(name, prompt=prompt, step="enhancing")
            model_entry = MODELS.get(cfg["model"])
            gen = self.generator_for(model_entry)
            urls = gen.edit(url, prompt, {**cfg, "_model_extra": _model_extra_args(model_entry)}, (w, h), cancelled, [char] if char else [])
            # Every returned image is already paid for, so count it now, not only once it's saved.
            self.add_spend(self.image_cost(cfg, len(urls)))
            self.set(name, step="downloading")
            made = []
            try:
                for u in urls:
                    out = self.save_result(gen, u, self.out_dir, name + "_v{:02d}.png", len(it["versions"]) + len(made) + 1)
                    made.append({"file": out.name, "prompt": prompt, "out_size": image_dims(out),
                                 "seconds": round(time.time() - t0), "model": cfg["model"],
                                 "quality": cfg["quality"] if MODELS[cfg["model"]]["kind"] == "gpt" else (f'{cfg["quality"]} · {cfg["resolution"]}' if MODELS[cfg["model"]]["kind"] == "gptres" else cfg["resolution"]),
                                 "made": time.strftime("%Y-%m-%d %H:%M"), "pick": False, "character": bool(char)})
            finally:
                # If one variation fails to download, the ones already saved still show up.
                if made:
                    with self.lock:
                        it["versions"] = it["versions"] + made
                    self.save_prompts()
            self.set(name, status="done", step="")
        except Cancelled:
            with self.lock:
                it.update(status=self._resting_status(it), step="", error=None, _cancel=False)
        except Exception as e:
            with self.lock:
                it.update(status="failed" if not it["versions"] else "done", step="", error=friendly(e, cfg.get("model")))
        finally:
            with self.lock:
                self.active -= 1


STATE = State()
FOLDER_REQUESTS = []           # main thread services these (tk dialogs want the main thread)


def open_folder(folder):
    """Point the app at another render folder. Safe only when nothing is running."""
    folder = Path(folder)
    if not folder.is_dir():
        raise RuntimeError("That folder no longer exists.")
    with STATE.lock:
        STATE.items = {}; STATE.order = []; STATE.clips = []; STATE.clip_urls = {}
        STATE.folder = folder
        STATE.out_dir = folder / OUTPUT_DIRNAME
        STATE.video_dir = STATE.out_dir / "video"
    STATE.out_dir.mkdir(exist_ok=True)
    STATE.scan(); STATE.load_clips()
    cfg = load_config()
    recent = [str(folder)] + [r for r in cfg.get("recent_folders", []) if r != str(folder)]
    cfg["recent_folders"] = recent[:8]
    save_config(cfg)


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"          # keep-alive; video seeking needs it to behave

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/":
            html = resource_path("web", "templates", "index.html").read_text(encoding="utf-8")
            return self._send(200, html, "text/html; charset=utf-8")
        if path.startswith("/oauth/") and path.endswith("/callback"):
            pid = path[len("/oauth/"):-len("/callback")]
            q = urllib.parse.parse_qs(parsed.query)
            pending = OAUTH_PENDING.pop(pid, None)
            code, state = (q.get("code") or [""])[0], (q.get("state") or [""])[0]
            page = lambda msg: self._send(200, f"<html><body style='font-family:sans-serif;padding:40px'>{msg}"
                                                 "<p>You can close this tab.</p></body></html>", "text/html; charset=utf-8")
            if not pending or state != pending["state"]:
                return page("Connect request expired or didn't match. Go back to Render Post and try Connect again.")
            defn = PROVIDERS.get(pid)
            if not defn or not code:
                return page("Something went wrong connecting. Go back to Render Post and try Connect again.")
            try:
                creds = _oauth_exchange(defn, code, pending["verifier"], f"http://127.0.0.1:{PORT}/oauth/{pid}/callback",
                                          client_id=pending.get("client_id", ""))
            except Exception as e:
                return page(f"Connecting failed: {friendly(e)}")
            update_providers_config(lambda c: c.setdefault("providers", {}).__setitem__(pid, creds))
            STATE.providers.pop(pid, None)
            return page(f"Connected to {defn.get('label', pid)}.")
        if path.startswith("/static/"):
            root = resource_path("web", "static").resolve()
            f = (root / urllib.parse.unquote(path[len("/static/"):])).resolve()
            if os.path.normcase(str(f.parent)) != os.path.normcase(str(root)) or not f.exists():
                return self._send(404, "not found", "text/plain")
            ctype = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8"}.get(f.suffix.lower(), "application/octet-stream")
            return self._send(200, f.read_bytes(), ctype)
        if path == "/api/state":
            STATE.last_seen = time.time(); STATE.seen_browser = True; STATE.bye_at = None
            cfg = load_config()
            return self._send(200, {
                "folder": str(STATE.folder), "has_key": bool(cfg["fal_key"]) or DEMO, "demo": DEMO,
                "recent": [r for r in cfg.get("recent_folders", []) if r != str(STATE.folder)],
                "character": {"file": "character.png?v=" + str(int(STATE.character_path().stat().st_mtime)) if STATE.character_path() else None,
                              "desc": cfg.get("character_desc", "")},
                "version": APP_VERSION, "latest": LATEST, "catalog": {**CATALOG_STATUS, "url": cfg.get("catalog_url", "") or MODEL_CATALOG_URL},
                "config": {k: v for k, v in cfg.items() if k not in ("fal_key", "providers", "custom_providers")},
                "size_options": SIZE_OPTIONS, "quality_options": QUALITY_OPTIONS,
                "models": {k: {"label": v["label"], "kind": v["kind"], "hint": v["hint"], "price": v.get("price"), "mult": v.get("mult"), "price_table": v.get("price_table"), "quality_opts": v.get("quality_opts"), "recommended": v.get("recommended", False), "provider": v.get("provider", "fal")} for k, v in MODELS.items()},
                "res_options": RES_OPTIONS, "variation_options": VARIATION_OPTIONS, "angle_options": ANGLE_OPTIONS,
                "picks": sum(1 for it in STATE.snapshot() for v in it["versions"] if v.get("pick")),
                "spend": float(cfg.get("spend") or 0), "spend_alert": float(cfg.get("spend_alert") or 10),
                "clips": STATE.clips_snapshot(),
                "providers": {k: {"label": v.get("label", k), "transport": v.get("transport"),
                                    "fields": (v.get("auth") or {}).get("fields", []),
                                    "auth_type": (v.get("auth") or {}).get("type"),
                                    "connected": bool(cfg.get("providers", {}).get(k))}
                              for k, v in PROVIDERS.items()},
                "video": {"res": VIDEO_RES, "models": {k: {"label": v["label"], "hint": v["hint"], "price": v["price"], "res": v.get("res"), "durations": v.get("durations"), "recommended": v.get("recommended", False), "min_duration": v.get("min_duration", 1), "provider": v.get("provider", "fal"), "char_ref": k in CHAR_REFERENCE_VIDEO_MODELS} for k, v in VIDEO_MODELS.items()},
                          "durations": VIDEO_DURATIONS,
                          "take_durations": TAKE_DURATIONS, "ffmpeg": bool(ffmpeg_exe()),
                          "music": sorted(p.name for p in STATE.folder.iterdir() if p.is_file() and p.suffix.lower() in MUSIC_EXT)},
                "active": STATE.active, "items": STATE.snapshot()})
        if path.startswith("/vid/"):
            f = (STATE.video_dir / urllib.parse.unquote(path[5:])).resolve()
            root = STATE.video_dir.resolve()
            if os.path.normcase(str(f.parent)) != os.path.normcase(str(root)) or not f.exists():
                return self._send(404, "not found", "text/plain")
            size = f.stat().st_size
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                try:
                    start = int(a) if a else max(0, size - int(b))
                    end = int(b) if (a and b) else end
                except ValueError:
                    start, end = 0, size - 1
                start = max(0, min(start, size - 1)); end = max(start, min(end, size - 1))
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "video/webm" if f.suffix.lower() == ".webm" else "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            try:
                with open(f, "rb") as fh:
                    fh.seek(start); left = end - start + 1
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk); left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if path.startswith("/img/"):
            kind, _, name = path[5:].partition("/")
            name = urllib.parse.unquote(name)
            base = STATE.folder if kind == "raw" else STATE.out_dir
            f = (base / name).resolve()
            if os.path.normcase(str(f.parent)) != os.path.normcase(str(base.resolve())) or not f.exists():
                return self._send(404, "not found", "text/plain")
            ct = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ct.get(f.suffix[1:].lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(data)
        if path == "/api/phrases":
            return self._send(200, {"phrases": load_phrases()})
        self._send(404, "not found", "text/plain")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        body = self._json()
        cfg = load_config()
        if path == "/api/video/stitch":
            ids = body.get("ids") or []
            files = []
            for cid in ids:
                c = STATE.clip(cid)
                if c and c["status"] == "done" and c["file"]:
                    files.append(STATE.video_dir / c["file"])
            if len(files) < 2:
                return self._send(400, {"error": "Pick at least two finished clips to stitch."})
            music = body.get("music")
            music = STATE.folder / music if music and (STATE.folder / music).exists() else None
            mstart = max(0.0, float(body.get("music_start") or 0))
            c = STATE.new_clip("reel", [{"clip": cid} for cid in ids], cfg)
            c.update(resolution="", prompt=f"{len(files)} clips, {cfg['crossfade']}s crossfade" + (f", music: {music.name}" + (f" from {mstart:g}s" if mstart else "") if music else ""))
            STATE.pool.submit(STATE._stitch_job, c["id"], files, float(cfg.get("crossfade", "0.6")), music, mstart)
            return self._send(200, {"ok": True, "id": c["id"]})
        if path == "/api/video/cancel":
            cid = body.get("id")
            with STATE.lock:
                for c in STATE.clips:
                    if (cid is None or c["id"] == cid) and c["status"] in ("queued", "working"):
                        c["_cancel"] = True
            return self._send(200, {"ok": True})
        if path == "/api/video/char_ref":
            # "Reference character" checkbox on a clip card (Seedance 2.5 / MiniMax H3 via Higgsfield
            # only) — explicit per-clip control, independent of how the picked frame was generated.
            STATE.clip_set(body.get("id"), char_ref=bool(body.get("on")))
            STATE.save_clips()
            return self._send(200, {"ok": True})
        if path == "/api/export_images":
            rows = []
            for it in STATE.snapshot():
                rows.append({"image": it["source_file"], "raw_image_url": it.get("url"), "next_prompt": it.get("prompt"),
                             "versions": [{"file": v["file"], "prompt": v.get("prompt"), "model": v.get("model"), "angle": bool(v.get("angle")), "pick": bool(v.get("pick"))} for v in it["versions"]]})
            out = STATE.out_dir / "prompts-export.json"
            out.write_text(json.dumps({"exported": time.strftime("%Y-%m-%d %H:%M"), "style_notes": cfg.get("style_notes", ""),
                                       "note": "raw_image_url is a fal-hosted copy of the raw render, valid for a limited time; null means it hasn't been uploaded this session.",
                                       "images": rows}, indent=2), encoding="utf-8")
            return self._send(200, {"ok": True, "file": out.name, "count": len(rows)})
        if path == "/api/video/export":
            # prompt + hosted image URL per clip draft, for people who run other video tools
            rows = []
            for c in STATE.clips_snapshot():
                if c["kind"] == "reel" or not c.get("prompt"):
                    continue
                srcs = []
                for src in c["sources"]:
                    key = (src["name"], src["file"])
                    srcs.append({"frame": src["file"], "image_url": STATE.clip_urls.get(key)})
                rows.append({"kind": c["kind"], "frames": srcs, "prompt": c["prompt"], "shots": c.get("shots"),
                             "duration": c.get("duration"), "status": c["status"]})
            STATE.video_dir.mkdir(exist_ok=True)
            out = STATE.video_dir / "prompts-export.json"
            out.write_text(json.dumps({"exported": time.strftime("%Y-%m-%d %H:%M"), "note": "image_url is a fal-hosted copy of the frame, valid for a limited time; null means it was never uploaded this session (press Write motion prompts once).", "clips": rows}, indent=2), encoding="utf-8")
            return self._send(200, {"ok": True, "file": out.name, "count": len(rows)})
        if path == "/api/video/clear_drafts":
            with STATE.lock:
                STATE.clips = [c for c in STATE.clips if not (c["kind"] != "reel" and c["status"] in ("ready", "failed"))]
            STATE.save_clips()
            return self._send(200, {"ok": True})
        if path == "/api/video/remove":
            cid = body.get("id")
            with STATE.lock:
                c = STATE.clip(cid)
                if c and c["status"] not in ("queued", "working"):
                    STATE.clips.remove(c)
                    if c.get("file") and body.get("delete_file"):
                        try:
                            (STATE.video_dir / c["file"]).unlink()
                        except Exception:
                            pass
            STATE.save_clips()
            return self._send(200, {"ok": True})
        if path == "/api/open":
            which = body.get("which")
            target = {"picks": STATE.out_dir / "picks", "video": STATE.video_dir, "root": STATE.folder}.get(which, STATE.out_dir)
            target.mkdir(exist_ok=True)
            try:
                if os.name == "nt":
                    os.startfile(str(target))
                else:
                    import subprocess
                    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)])
            except Exception as e:
                return self._send(500, {"error": str(e)})
            return self._send(200, {"ok": True})
        if path == "/api/rescan":
            STATE.scan()
            STATE.music_dirty = True
            return self._send(200, {"ok": True, "pending": sum(1 for it in STATE.snapshot() if it["status"] == "pending")})
        if path == "/api/pick":
            name, file = body.get("name"), body.get("file")
            it = STATE.items.get(name)
            if not it:
                return self._send(404, {"error": "unknown image"})
            picks = STATE.out_dir / "picks"; picks.mkdir(exist_ok=True)
            with STATE.lock:
                for v in it["versions"]:
                    if v["file"] == file:
                        v["pick"] = not v.get("pick")
                        dst = picks / v["file"]
                        if v["pick"]:
                            shutil.copy2(STATE.out_dir / v["file"], dst)
                        elif dst.exists():
                            dst.unlink()
            STATE.save_prompts()
            return self._send(200, {"ok": True})
        if path == "/api/delete_version":
            name, file = body.get("name"), body.get("file")
            it = STATE.items.get(name)
            if not it or not any(v["file"] == file for v in it["versions"]):
                return self._send(404, {"error": "unknown version"})
            if it["status"] in ("queued", "working"):
                return self._send(400, {"error": "That image is busy."})
            trash = STATE.out_dir / "trash"; trash.mkdir(exist_ok=True)
            try:
                src = STATE.out_dir / file
                if src.exists():
                    # Version numbers get reused after a delete, so trash can already hold an older
                    # file of this name; never overwrite it (shutil.move would on Windows).
                    dest, k = trash / file, 2
                    while dest.exists():
                        dest = trash / f"{src.stem} ({k}){src.suffix}"
                        k += 1
                    shutil.move(str(src), str(dest))
                pk = STATE.out_dir / "picks" / file
                if pk.exists():
                    pk.unlink()
            except Exception as e:
                return self._send(500, {"error": str(e)})
            with STATE.lock:
                it["versions"] = [v for v in it["versions"] if v["file"] != file]
                if not it["versions"]:
                    it["status"] = "ready" if it["prompt"] else "pending"
            STATE.save_prompts()
            return self._send(200, {"ok": True})
        if path == "/api/compare":
            name, file = body.get("name"), body.get("file")
            it = STATE.items.get(name)
            if not it or not file:
                return self._send(404, {"error": "unknown image"})
            try:
                out = make_compare(STATE.folder / it["source_file"], STATE.out_dir / file, STATE.out_dir / "compare")
            except Exception as e:
                return self._send(500, {"error": friendly(e)})
            return self._send(200, {"ok": True, "file": out.name})
        if path == "/api/cancel":
            STATE.cancel(body.get("name"))
            return self._send(200, {"ok": True})
        if path == "/api/add_images":
            added = 0
            for f in body.get("files") or []:
                name = Path(str(f.get("name") or "")).name
                if not name or Path(name).suffix.lower() not in EXTENSIONS:
                    continue
                data = str(f.get("data") or "")
                if "," in data:
                    data = data.split(",", 1)[1]
                try:
                    raw = base64.b64decode(data)
                except Exception:
                    continue
                dest = STATE.folder / name; k = 2
                while dest.exists():
                    dest = STATE.folder / f"{Path(name).stem}-{k}{Path(name).suffix}"; k += 1
                dest.write_bytes(raw); added += 1
            STATE.scan()
            return self._send(200, {"ok": True, "added": added})
        if path == "/api/character/upload":
            data = body.get("data") or ""
            if "," in data:
                data = data.split(",", 1)[1]
            try:
                raw = base64.b64decode(data)
                from PIL import Image
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((2048, 2048))
                im.save(STATE.out_dir / "character.png", "PNG")
            except Exception as e:
                return self._send(400, {"error": f"Couldn't read that image ({e})."})
            cfg["character_desc"] = ""; save_config(cfg)
            return self._send(200, {"ok": True})
        if path == "/api/character/clear":
            p = STATE.out_dir / "character.png"
            if p.exists():
                p.unlink()
            cfg["character_desc"] = ""; save_config(cfg)
            return self._send(200, {"ok": True})
        if path == "/api/folder":
            if STATE.active:
                return self._send(400, {"error": "Wait for the current jobs to finish before switching folders."})
            target = body.get("path")
            if body.get("browse"):
                FOLDER_REQUESTS.append(True)
                return self._send(200, {"ok": True, "browsing": True})
            try:
                open_folder(target)
            except Exception as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True})
        if path == "/api/bye":
            STATE.bye_at = time.time()
            return self._send(200, {"ok": True})
        if path == "/api/quit":
            self._send(200, {"ok": True})
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        if path == "/api/config":
            if "img_mode" in body:
                cfg["img_mode"] = "grid" if body["img_mode"] == "grid" else "detail"
            if "more_open" in body:
                cfg["more_open"] = bool(body["more_open"])
            if "spend_alert" in body:
                try:
                    cfg["spend_alert"] = float(body["spend_alert"])
                except (TypeError, ValueError):
                    pass
            for k in ("model", "quality", "long_edge", "resolution", "variations", "angles", "style_notes",
                      "video_model", "video_res", "video_duration", "take_duration", "crossfade", "motion_notes", "shots", "video_frames", "energy",
                      "character_note"):
                if k in body:
                    cfg[k] = str(body[k])
            if "video_audio" in body:
                cfg["video_audio"] = bool(body["video_audio"])
            if "show_all_models" in body:
                cfg["show_all_models"] = bool(body["show_all_models"])
            if "catalog_url" in body:
                cfg["catalog_url"] = str(body["catalog_url"]).strip()
                save_config(cfg); load_catalog()
            if "take_character" in body:
                cfg["take_character"] = bool(body["take_character"])
            if cfg["model"] not in MODELS:
                cfg["model"] = DEFAULT_CONFIG["model"]
            if "review_first" in body:
                cfg["review_first"] = bool(body["review_first"])
            if body.get("fal_key"):
                key = body["fal_key"].strip()
                if not DEMO:
                    try:
                        Fal(key).check()
                    except Exception as e:
                        msg = "fal rejected that key. Check it's copied in full and still active." if "401" in str(e) \
                            else f"Could not reach fal: {e}"
                        return self._send(400, {"error": msg})
                cfg["fal_key"] = key
                STATE.fal = None
            save_config(cfg)
            return self._send(200, {"ok": True})
        if path == "/api/item_config":
            name = body.get("name")
            if name not in STATE.items:
                return self._send(404, {"error": "unknown image"})
            STATE.set(name, character_on=bool(body.get("character_on")), character_note=str(body.get("character_note") or ""))
            STATE.save_prompts()
            return self._send(200, {"ok": True})
        if path == "/api/phrases/add":
            text = str(body.get("text") or "").strip()
            if not text:
                return self._send(400, {"error": "Nothing selected to save."})
            phrases = load_phrases()
            phrases.append({"id": uuid.uuid4().hex, "text": text})
            save_phrases(phrases)
            return self._send(200, {"ok": True, "phrases": phrases})
        if path == "/api/phrases/delete":
            pid = body.get("id")
            phrases = load_phrases()
            if not any(p["id"] == pid for p in phrases):
                return self._send(404, {"error": "unknown phrase"})
            phrases = [p for p in phrases if p["id"] != pid]
            save_phrases(phrases)
            return self._send(200, {"ok": True, "phrases": phrases})
        if path == "/api/providers/custom":
            pid = str(body.get("id") or "").strip()
            if body.get("remove"):
                update_providers_config(lambda c: c.get("custom_providers", {}).pop(pid, None))
                return self._send(200, {"ok": True})
            defn = body.get("definition")
            if not pid or not isinstance(defn, dict):
                return self._send(400, {"error": "Need a provider id and a definition object."})
            if not _provider_defn_valid(defn):
                return self._send(400, {"error": "Definition needs a transport (rest_async/rest_sync/mcp_http), operations, and base_url (or mcp_url for mcp_http)."})
            update_providers_config(lambda c: c.setdefault("custom_providers", {}).__setitem__(pid, defn))
            _merge_providers({pid: defn})
            return self._send(200, {"ok": True})
        if path == "/api/providers/connect":
            pid = str(body.get("id") or "").strip()
            if pid not in PROVIDERS:
                return self._send(404, {"error": "Unknown provider."})
            fields = body.get("fields") or {}
            needed = (PROVIDERS[pid].get("auth") or {}).get("fields", [])
            if needed and not all(str(fields.get(f, "")).strip() for f in needed):
                return self._send(400, {"error": "Fill in every field."})
            creds = {k: str(v).strip() for k, v in fields.items()}
            update_providers_config(lambda c: c.setdefault("providers", {}).__setitem__(pid, creds))
            STATE.providers.pop(pid, None)   # rebuild with the new credentials next time it's used
            return self._send(200, {"ok": True})
        if path == "/api/providers/oauth/start":
            # One-time interactive step for an oauth2 provider: open the system browser to its
            # authorize URL. Every actual generation call afterward is headless, using the stored
            # (and auto-refreshed) token — see /oauth/<id>/callback below.
            pid = str(body.get("id") or "").strip()
            defn = PROVIDERS.get(pid)
            auth = (defn or {}).get("auth") or {}
            if not defn or auth.get("type") != "oauth2":
                return self._send(404, {"error": "Unknown OAuth provider."})
            if DEMO:
                # Demo mode fakes the whole browser round-trip so Connect/Disconnect and the
                # dropdown-gating UI can be exercised without a real account — matches how DemoFal
                # already stands in for fal.ai everywhere else in --demo mode.
                update_providers_config(lambda c: c.setdefault("providers", {}).__setitem__(pid, {"access_token": "demo", "refresh_token": "demo"}))
                STATE.providers.pop(pid, None)
                return self._send(200, {"ok": True, "demo": True})
            redirect_uri = f"http://127.0.0.1:{PORT}/oauth/{pid}/callback"
            client_id = auth.get("client_id", "")
            if auth.get("registration_endpoint"):
                try:
                    client_id = _oauth_register(auth, redirect_uri)
                except Exception as e:
                    return self._send(500, {"error": f"Couldn't register with {defn.get('label', pid)}: {friendly(e)}"})
            verifier = base64.urlsafe_b64encode(secrets.token_bytes(40)).decode().rstrip("=")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            state = secrets.token_hex(16)
            OAUTH_PENDING[pid] = {"verifier": verifier, "state": state, "client_id": client_id}
            params = {"client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri,
                      "scope": auth.get("scope", ""), "state": state,
                      "code_challenge": challenge, "code_challenge_method": "S256"}
            return self._send(200, {"ok": True, "url": auth["authorize_url"] + "?" + urllib.parse.urlencode(params)})
        if path == "/api/providers/disconnect":
            pid = str(body.get("id") or "").strip()
            update_providers_config(lambda c: c.get("providers", {}).pop(pid, None))
            STATE.providers.pop(pid, None)
            return self._send(200, {"ok": True})
        if not cfg["fal_key"] and not DEMO:
            return self._send(400, {"error": "Add your fal key first."})
        if STATE.fal is None:
            try:
                fal = DemoFal() if DEMO else Fal(cfg["fal_key"])
                if not DEMO:
                    fal.check()
                STATE.fal = fal
            except Exception as e:
                if "401" in str(e):
                    return self._send(401, {"error": "fal rejected the saved key.", "need_key": True})
                return self._send(500, {"error": friendly(e)})
        if path == "/api/character/generate":
            desc = (body.get("description") or "").strip()
            if len(desc) < 8:
                return self._send(400, {"error": "Describe the person in a sentence or two."})
            try:
                url = STATE.fal.generate_character(desc)
                tmp = STATE.out_dir / "character.tmp.png"
                STATE.fal.download(url, tmp)
                shutil.move(str(tmp), str(STATE.out_dir / "character.png"))
            except Exception as e:
                return self._send(500, {"error": friendly(e)})
            cfg["character_desc"] = desc; save_config(cfg)
            STATE.add_spend(0.15)
            return self._send(200, {"ok": True})
        if path == "/api/angles":
            name, file = body.get("name"), body.get("file")
            it = STATE.items.get(name)
            if not it or not any(v["file"] == file for v in it["versions"]):
                return self._send(404, {"error": "unknown version"})
            if it["status"] in ("queued", "working"):
                return self._send(400, {"error": "That image is busy."})
            if "character_on" in body:
                STATE.set(name, character_on=bool(body.get("character_on")), character_note=str(body.get("character_note") or ""))
            with STATE.lock:
                it.update(status="queued", step="waiting", error=None, _cancel=False)
            STATE.pool.submit(STATE._angles_job, name, file, _live_cfg(cfg, body))
            return self._send(200, {"ok": True})
        if path == "/api/video/prompts":
            # Create clip drafts from picks and write a motion prompt for each (or one take prompt).
            picks = body.get("picks") or []
            picks = [p for p in picks if p.get("name") in STATE.items and
                     (p.get("file") == STATE.items[p["name"]]["source_file"] or any(v["file"] == p.get("file") for v in STATE.items[p["name"]]["versions"]))]
            if not picks:
                return self._send(400, {"error": "Pick at least one version first."})
            stage = "prompt" if cfg.get("review_first", True) else "full"
            made = []
            def draft_for(kind, sources):
                # an unsent draft for the same frame(s) gets rewritten, not duplicated
                key = [(x["name"], x["file"]) for x in sources]
                for c in STATE.clips:
                    if c["kind"] == kind and c["status"] in ("ready", "failed") and [(x["name"], x["file"]) for x in c["sources"]] == key:
                        return c
                return None
            if body.get("mode") == "take":
                c = draft_for("take", picks) or STATE.new_clip("take", picks, cfg)
                with STATE.lock:
                    c.update(status="queued", step="waiting", error=None, _cancel=False, sources=picks, **STATE._clip_cfg_fields("take", cfg))
                made.append(c["id"]); STATE.pool.submit(STATE._clip_job, c["id"], stage, None, cfg)
            else:
                for pk in picks:
                    c = draft_for("clip", [pk]) or STATE.new_clip("clip", [pk], cfg)
                    with STATE.lock:
                        c.update(status="queued", step="waiting", error=None, _cancel=False, **STATE._clip_cfg_fields("clip", cfg))
                    made.append(c["id"]); STATE.pool.submit(STATE._clip_job, c["id"], stage, None, cfg)
            STATE.save_clips()
            return self._send(200, {"ok": True, "ids": made})
        if path == "/api/video/make":
            prompts = body.get("prompts") or {}
            ids = body.get("ids") or [c["id"] for c in STATE.clips_snapshot() if c["status"] in ("ready", "failed")]
            for cid in ids:
                c = STATE.clip(cid)
                if not c or c["kind"] == "reel" or c["status"] in ("queued", "working"):
                    continue
                p = (prompts.get(cid) or c["prompt"] or "").strip()
                if c["status"] == "done":                      # remake: new draft, keep the old clip
                    c = STATE.new_clip(c["kind"], c["sources"], cfg)
                with STATE.lock:
                    # A draft takes the current Video model/resolution/duration, the same as the
                    # confirm dialog priced it, not whatever was selected when its prompt was written.
                    c.update(status="queued", step="waiting", error=None, _cancel=False, prompt=p,
                             **STATE._clip_cfg_fields(c["kind"], cfg))
                STATE.pool.submit(STATE._clip_job, c["id"], "enhance" if p else "full", p or None, cfg)
            STATE.save_clips()
            return self._send(200, {"ok": True})
        if path == "/api/run":
            # Stage 1: write prompts for anything new. In review mode, stop there.
            STATE.scan()
            stage = "prompt" if cfg.get("review_first", True) else "full"
            everything = bool(body.get("all"))       # new batch: fresh prompts for every image
            for it in STATE.snapshot():
                if everything or it["status"] == "pending" or (it["status"] == "failed" and not it["prompt"]):
                    STATE.queue(it["name"], stage, None, cfg)
            return self._send(200, {"ok": True})
        notes_now = cfg["style_notes"].strip()
        def stale(it):
            return bool(it["prompt"]) and (it.get("notes_used") or "") != notes_now
        if path == "/api/revise":
            # Style notes changed: update every prompt that was written under the old notes.
            for it in STATE.snapshot():
                if it["status"] in ("ready", "failed", "done") and stale(it):
                    STATE.queue(it["name"], "revise", None, cfg)
            return self._send(200, {"ok": True})
        if path == "/api/enhance_all":
            # Stage 2: send every reviewed prompt. Prompts arrive from the page so edits count.
            prompts = body.get("prompts") or {}
            char = body.get("char") or {}
            auto_revise = bool(body.get("revise_stale"))
            only = set(body.get("names") or [])
            live = _live_cfg(cfg, body)
            for it in STATE.snapshot():
                if it["status"] not in ("ready", "failed", "done"):
                    continue
                if only and it["name"] not in only:
                    continue
                p = (prompts.get(it["name"]) or it["prompt"] or "").strip()
                if not p:
                    continue
                c = char.get(it["name"])
                if c:
                    STATE.set(it["name"], character_on=bool(c.get("character_on")), character_note=str(c.get("character_note") or ""))
                hand_edited = p != (it["prompt"] or "").strip()
                if auto_revise and stale(it) and not hand_edited:
                    STATE.queue(it["name"], "revise_full", None, live)   # update prompt, then enhance
                else:
                    STATE.set(it["name"], prompt=p)
                    STATE.queue(it["name"], "enhance", p, live)
            STATE.save_prompts()
            return self._send(200, {"ok": True})
        if path == "/api/regenerate":
            # One image, with exactly the prompt in its box. Empty box = write a fresh prompt first.
            name = body.get("name")
            if name not in STATE.items:
                return self._send(404, {"error": "unknown image"})
            if "character_on" in body:
                STATE.set(name, character_on=bool(body.get("character_on")), character_note=str(body.get("character_note") or ""))
            live = _live_cfg(cfg, body)
            prompt = (body.get("prompt") or "").strip() or None
            if body.get("rewrite"):
                STATE.queue(name, "prompt", None, live)          # fresh prompt for this image only
            elif prompt:
                STATE.set(name, prompt=prompt)
                STATE.save_prompts()
                STATE.queue(name, "enhance", prompt, live)
            else:
                STATE.queue(name, "full", None, live)
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})


# ---------------------------------------------------------------- main
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def ensure_packages():
    """First run on a fresh machine: install what's missing, then continue."""
    if getattr(sys, "frozen", False):
        return True   # everything is bundled in the exe
    missing = []
    try:
        import PIL  # noqa
    except ImportError:
        missing.append("pillow")
    if not DEMO:
        try:
            import fal_client  # noqa
        except ImportError:
            missing.append("fal-client")
    try:
        import imageio_ffmpeg  # noqa
    except ImportError:
        missing.append("imageio-ffmpeg")      # bundled ffmpeg, used for stitching reels
    if not missing:
        return True
    print(f"First run: installing {', '.join(missing)} (one time, needs internet)...")
    import subprocess
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *missing])
    except Exception as e:
        print(f"\nCould not install automatically ({e}).")
        print(f"Open a terminal and run:  {sys.executable} -m pip install {' '.join(missing)}")
        return False
    print("Installed.\n")
    return True


LATEST = {"version": None, "url": None}


CATALOG_STATUS = {"url": "", "ok": None, "note": ""}


PORT = None                     # set once main() binds the server; used to build the OAuth redirect_uri
OAUTH_PENDING = {}              # provider id -> {"verifier": ..., "state": ...} for an in-flight one-time connect


def _provider_defn_valid(v):
    if not (isinstance(v, dict) and v.get("transport") in PROVIDER_TRANSPORTS and v.get("operations")):
        return False
    return bool(v.get("mcp_url")) if v["transport"] == "mcp_http" else bool(v.get("base_url"))


def _merge_providers(d):
    for k, v in (d or {}).items():
        if _provider_defn_valid(v):
            PROVIDERS[k] = {**PROVIDERS.get(k, {}), **v}


def _oauth_register(auth, redirect_uri):
    """Dynamic Client Registration (RFC 7591): some providers (e.g. Higgsfield's Clerk-backed
    auth) let any new client register itself on the spot instead of requiring a pre-arranged
    client_id — this is how RenderPost gets one without contacting the vendor first. Registered
    fresh at the start of every connect flow rather than cached long-term, since RenderPost's own
    redirect_uri port (free_port()) changes on every launch and a stale registration's redirect_uri
    would no longer match."""
    body = json.dumps({"client_name": APP_NAME, "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none",
                        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                        "application_type": "native"}).encode("utf-8")
    req = urllib.request.Request(auth["registration_endpoint"], data=body, method="POST",
                                   headers={"Content-Type": "application/json", "User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        reg = json.loads(r.read().decode("utf-8"))
    if not reg.get("client_id"):
        raise RuntimeError("Dynamic client registration didn't return a client_id.")
    return reg["client_id"]


def _oauth_exchange(defn, code, verifier, redirect_uri, client_id=""):
    """Trade the one-time authorization code for tokens (PKCE, no client secret — this app never
    ships one). Standard OAuth2 form-encoded token endpoint; returns whatever fields the provider's
    auth.fields declares (typically access_token/refresh_token), plus the client_id actually used
    (needed later for a refresh_token exchange with the same client)."""
    auth = defn.get("auth") or {}
    data = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                                     "client_id": client_id or auth.get("client_id", ""), "code_verifier": verifier}).encode()
    req = urllib.request.Request(auth["token_url"], data=data, method="POST",
                                   headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        tok = json.loads(r.read().decode("utf-8"))
    fields = auth.get("fields") or ["access_token", "refresh_token"]
    creds = {f: tok.get(f, "") for f in fields if tok.get(f)}
    if client_id:
        creds["client_id"] = client_id
    return creds


def load_catalog():
    """Merge a remote model catalog over the built-in tables, if configured, then always merge
    the user's own locally-pasted custom providers over that (works even offline / with no
    catalog_url set, since those never depend on a network fetch)."""
    url = (load_config().get("catalog_url") or MODEL_CATALOG_URL or "").strip()
    CATALOG_STATUS.update(url=url, ok=None, note="")
    if url:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
            # A model dispatches to fal via "endpoint"/"i2v", or to an aggregator via "provider" —
            # either is enough to be usable; "kind" (image) is always required, it drives the UI controls.
            for k, v in (d.get("image") or {}).items():
                if isinstance(v, dict) and v.get("kind") in ("gpt", "nano", "gptres") and (v.get("endpoint") or v.get("provider")):
                    MODELS[k] = {**MODELS.get(k, {}), **v}
            n = 0
            for k, v in (d.get("video") or {}).items():
                if isinstance(v, dict) and (v.get("i2v") or v.get("provider")):
                    VIDEO_MODELS[k] = {**VIDEO_MODELS.get(k, {}), **v}; n += 1
            n += sum(1 for v in (d.get("image") or {}).values() if isinstance(v, dict) and v.get("kind") in ("gpt", "nano", "gptres"))
            _merge_providers(d.get("providers"))
            CATALOG_STATUS.update(ok=True, note=f"{n} model entr{'y' if n == 1 else 'ies'} loaded")
        except Exception as e:
            CATALOG_STATUS.update(ok=False, note=str(e)[:120])
    _merge_providers(load_config().get("custom_providers"))


def check_updates():
    if not UPDATE_URL:
        return
    try:
        req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode("utf-8"))
        tag = str(d.get("tag_name") or d.get("version") or "").lstrip("v")
        url = d.get("html_url") or d.get("url")
        def key(v):
            return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))
        if tag and key(tag) > key(APP_VERSION):
            LATEST.update(version=tag, url=url)
    except Exception:
        pass


def folder_watch():
    """Pick up renders dropped into the folder while the app is open."""
    last = None
    while True:
        time.sleep(6)
        try:
            if not STATE.folder or STATE.active:
                continue
            names = tuple(p.name for p in find_images(STATE.folder))
            if last is not None and names != last:
                STATE.scan(); STATE.music_dirty = True
            last = names
        except Exception:
            pass


def watchdog():
    """Exit when the page says goodbye and doesn't come back, or after a long silence.
    Background tabs poll slowly (browsers throttle them), so silence alone must be long."""
    while True:
        time.sleep(5)
        now = time.time()
        idle = now - STATE.last_seen
        if STATE.active:
            continue
        if STATE.bye_at and now - STATE.bye_at > 60 and STATE.last_seen < STATE.bye_at:
            os._exit(0)
        if (STATE.seen_browser and idle > 30 * 60) or (not STATE.seen_browser and idle > 10 * 60):
            os._exit(0)


def main():
    if sys.stdout is None or sys.stderr is None:       # built with --noconsole
        logf = open(config_dir() / "log.txt", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = logf
        print(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} start")
    if not ensure_packages():
        return 1
    install_https_trust()

    STATE.folder = pick_folder()
    STATE.out_dir = STATE.folder / OUTPUT_DIRNAME
    open_folder(STATE.folder)

    port = free_port()
    global PORT
    PORT = port
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"{APP_NAME} {APP_VERSION}{' (demo)' if DEMO else ''}")
    print(f"Folder:  {STATE.folder}")
    print(f"Renders: {len(STATE.order)}")
    print(f"Open:    {url}")
    print("\nKeep this window open while you work. Close it when you're done.")
    if not webbrowser.open(url):
        print("Your browser did not open on its own. Copy the address above into it.")
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=folder_watch, daemon=True).start()
    threading.Thread(target=check_updates, daemon=True).start()
    threading.Thread(target=load_catalog, daemon=True).start()
    try:
        while True:
            time.sleep(0.5)
            if FOLDER_REQUESTS:
                FOLDER_REQUESTS.pop()
                try:
                    import tkinter as tk
                    from tkinter import filedialog
                    root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
                    chosen = filedialog.askdirectory(title="Choose a folder of renders", initialdir=str(STATE.folder))
                    root.destroy()
                    if chosen:
                        open_folder(chosen)
                except Exception as e:
                    print(f"folder picker: {e}")
    except KeyboardInterrupt:
        pass
    server.shutdown()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        print("\nSomething went wrong:\n")
        traceback.print_exc()
        code = 1
    if code != 0 and os.name == "nt":
        input("\nPress Enter to close.")
    sys.exit(code)

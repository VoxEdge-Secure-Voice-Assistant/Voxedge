"""
Knowledge & Q&A service — answers general, medical, weather, and current-affairs
queries using a local Ollama LLM augmented with optional live web/news/weather
lookups when internet access is available.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests

from app.core.config import settings

logger = logging.getLogger(__name__)

_MEDICAL_TERMS_RE = re.compile(
    r"\b(?:symptom|symptoms|medicine|medicines|medication|tablet|pill|dosage|dose|"
    r"fever|headache|cough|cold|flu|infection|diabetes|blood\s+pressure|bp|"
    r"cholesterol|asthma|arthritis|pain|ache|rash|allergy|vitamin|side\s+effects?|"
    r"treatment|remedy|cure|diagnosis|disease|illness|health|diet|nutrition|"
    r"dehydration|paracetamol|ibuprofen|aspirin|antibiotic|insulin|vaccine)\b",
    re.IGNORECASE,
)

_WEATHER_RE = re.compile(
    r"\b(?:weather|temperature|forecast|rain|raining|humidity|humid|climate|sunny|cloudy|storm)\b",
    re.IGNORECASE,
)

_NEWS_RE = re.compile(
    r"\b(?:news|headlines?|current\s+affairs?|latest|today|recent|happened|update|updates|"
    r"election|match|score|won|president|prime\s+minister|stock|market|price)\b",
    re.IGNORECASE,
)

_MEDICAL_DISCLAIMER = "Please consult a doctor or healthcare professional for personalized medical advice."


@dataclass
class KnowledgeAnswer:
    """Structured answer returned by KnowledgeService."""

    answer: str
    source: str  # "ollama+web", "ollama", "web_fallback", "offline_fallback"
    model_used: str | None = None
    live_context_used: bool = False
    is_medical: bool = False
    reason: str = ""


class KnowledgeService:
    """Local-first Q&A engine powered by Ollama + optional live web/weather/news context."""

    def __init__(self) -> None:
        self.api_base = settings.slm_api_base.rstrip("/")
        self.preferred_model = settings.qa_ollama_model
        self.timeout = settings.qa_timeout_seconds

    def answer_query(
        self,
        query: str,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> KnowledgeAnswer:
        """Answer a natural-language question using live context (if relevant) and local Ollama."""
        cleaned = (query or "").strip()
        if not cleaned:
            return KnowledgeAnswer(
                answer="Could you please repeat your question?",
                source="offline_fallback",
                reason="Empty query.",
            )

        is_medical = bool(_MEDICAL_TERMS_RE.search(cleaned))
        live_context = ""
        live_source_label = ""

        if settings.qa_web_search_enabled:
            live_context, live_source_label = self._fetch_live_context(cleaned)

        model_name = self._resolve_ollama_model()
        if model_name:
            ollama_reply = self._query_ollama(
                query=cleaned,
                model_name=model_name,
                live_context=live_context,
                is_medical=is_medical,
                conversation_history=conversation_history,
            )
            if ollama_reply:
                final_answer = self._ensure_medical_disclaimer(ollama_reply, is_medical)
                return KnowledgeAnswer(
                    answer=final_answer,
                    source="ollama+web" if live_context else "ollama",
                    model_used=model_name,
                    live_context_used=bool(live_context),
                    is_medical=is_medical,
                    reason=(
                        f"Answered locally by Ollama ({model_name})"
                        + (f" with live {live_source_label}." if live_context else ".")
                    ),
                )

        # Ollama unavailable — if we got live weather/news/wiki data, still give a useful answer
        if live_context:
            fallback_msg = live_context
            if is_medical:
                fallback_msg = f"{fallback_msg} {_MEDICAL_DISCLAIMER}"
            return KnowledgeAnswer(
                answer=fallback_msg,
                source="web_fallback",
                live_context_used=True,
                is_medical=is_medical,
                reason=f"Ollama unavailable; returned live {live_source_label} summary.",
            )

        return KnowledgeAnswer(
            answer=(
                "My local AI model (Ollama) is not running right now, and I am offline. "
                "Start Ollama and pull a small model (for example: 'ollama pull qwen2.5:1.5b') "
                "so I can answer questions locally."
            ),
            source="offline_fallback",
            is_medical=is_medical,
            reason="Ollama server unreachable and no live web context available.",
        )

    # ── Live Web / Weather / News Helpers ────────────────────────────────────

    def _fetch_live_context(self, query: str) -> tuple[str, str]:
        """Fetch concise real-time context for weather, current affairs, or facts."""
        if _WEATHER_RE.search(query):
            weather_info = self._fetch_weather(query)
            if weather_info:
                return weather_info, "weather data"

        if _NEWS_RE.search(query):
            news_info = self._fetch_google_news(query)
            if news_info:
                return news_info, "news headlines"

        # For general factual/current questions, try DuckDuckGo Instant Answer then news search
        ddg_info = self._fetch_duckduckgo_instant(query)
        if ddg_info:
            return ddg_info, "web summary"

        return "", ""

    def _extract_location(self, query: str) -> str | None:
        """Extract city/location after prepositions like 'in Delhi' or 'for Mumbai'."""
        match = re.search(
            r"\b(?:in|at|for|of)\s+([a-zA-Z][a-zA-Z\s]{1,30}?)(?:\s+(?:today|tomorrow|now|right now|this week)|\?|$)",
            query,
            re.IGNORECASE,
        )
        if not match:
            return None
        candidate = match.group(1).strip(" .,?!")
        stop_words = {"the", "my", "this", "that", "today", "now", "area", "city", "outside"}
        if candidate.lower() in stop_words:
            return None
        return candidate

    def _fetch_weather(self, query: str) -> str:
        """Fetch live weather using Open-Meteo (if city given) or wttr.in auto-location."""
        city = self._extract_location(query)
        try:
            if city:
                geo = requests.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": city, "count": 1, "language": "en", "format": "json"},
                    timeout=2.5,
                )
                geo.raise_for_status()
                results = geo.json().get("results") or []
                if results:
                    loc = results[0]
                    lat, lon = loc["latitude"], loc["longitude"]
                    place = ", ".join(p for p in [loc.get("name"), loc.get("country")] if p)
                    wx = requests.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": lat,
                            "longitude": lon,
                            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code",
                            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                            "forecast_days": 1,
                            "timezone": "auto",
                        },
                        timeout=2.5,
                    )
                    wx.raise_for_status()
                    data = wx.json()
                    cur = data.get("current", {})
                    daily = data.get("daily", {})
                    desc = self._weather_code_text(cur.get("weather_code"))
                    temp = cur.get("temperature_2m")
                    feels = cur.get("apparent_temperature")
                    hum = cur.get("relative_humidity_2m")
                    wind = cur.get("wind_speed_10m")
                    tmax = (daily.get("temperature_2m_max") or [None])[0]
                    tmin = (daily.get("temperature_2m_min") or [None])[0]
                    rain = (daily.get("precipitation_probability_max") or [None])[0]
                    return (
                        f"Current weather in {place}: {desc}, {temp}°C (feels like {feels}°C), "
                        f"humidity {hum}%, wind {wind} km/h. "
                        f"Today's range is {tmin}°C to {tmax}°C with {rain}% chance of rain."
                    )

            # Auto-location fallback via wttr.in
            resp = requests.get(
                f"https://wttr.in/{urllib.parse.quote(city or '')}?format=j1",
                headers={"User-Agent": "VoxEdge/2.0"},
                timeout=3.0,
            )
            resp.raise_for_status()
            w = resp.json()
            cur = (w.get("current_condition") or [{}])[0]
            area = (w.get("nearest_area") or [{}])[0]
            area_name = ((area.get("areaName") or [{}])[0]).get("value") or city or "your area"
            country = ((area.get("country") or [{}])[0]).get("value") or ""
            place = f"{area_name}, {country}".strip(", ")
            desc = ((cur.get("weatherDesc") or [{}])[0]).get("value", "Clear")
            return (
                f"Current weather in {place}: {desc}, {cur.get('temp_C')}°C "
                f"(feels like {cur.get('FeelsLikeC')}°C), humidity {cur.get('humidity')}%, "
                f"wind {cur.get('windspeedKmph')} km/h."
            )
        except Exception as exc:
            logger.debug("Weather lookup failed: %s", exc)
            return ""

    def _fetch_google_news(self, query: str) -> str:
        """Fetch top 3 headlines from Google News RSS for current affairs."""
        try:
            # Strip generic filler words to keep search focused
            cleaned_q = re.sub(
                r"\b(?:what is|what are|tell me|give me|latest|today'?s|current affairs|news about|news on|news)\b",
                "",
                query,
                flags=re.IGNORECASE,
            ).strip(" ?.")

            if cleaned_q and len(cleaned_q) >= 3:
                url = (
                    "https://news.google.com/rss/search?"
                    + urllib.parse.urlencode({"q": cleaned_q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
                )
            else:
                url = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"

            resp = requests.get(url, headers={"User-Agent": "VoxEdge/2.0"}, timeout=3.0)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            items = root.findall(".//item")[:4]
            headlines = []
            for item in items:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    headlines.append(f"- {title}" + (f" ({pub[:16]})" if pub else ""))
            if headlines:
                return "Latest headlines:\n" + "\n".join(headlines)
        except Exception as exc:
            logger.debug("News RSS lookup failed: %s", exc)
        return ""

    def _fetch_duckduckgo_instant(self, query: str) -> str:
        """Fetch a quick factual abstract from DuckDuckGo Instant Answer API."""
        try:
            resp = requests.get(
                "https://api.duckduckgo.com/",
                params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
                headers={"User-Agent": "VoxEdge/2.0"},
                timeout=2.5,
            )
            resp.raise_for_status()
            data = resp.json()
            abstract = (data.get("AbstractText") or "").strip()
            answer = (data.get("Answer") or "").strip()
            if answer:
                return answer
            if abstract:
                return abstract
        except Exception as exc:
            logger.debug("DuckDuckGo lookup failed: %s", exc)
        return ""

    # ── Ollama Local LLM Helpers ─────────────────────────────────────────────

    def _resolve_ollama_model(self) -> str | None:
        """Return configured Ollama model if available, or auto-pick an installed model."""
        try:
            resp = requests.get(f"{self.api_base}/api/tags", timeout=1.5)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
            if not models:
                return None

            # Exact or prefix match for preferred model
            if self.preferred_model in models:
                return self.preferred_model
            pref_base = self.preferred_model.split(":")[0]
            for name in models:
                if name.split(":")[0] == pref_base:
                    return name

            # Otherwise return first installed model
            return models[0]
        except Exception as exc:
            logger.debug("Ollama /api/tags unavailable: %s", exc)
            return None

    def _query_ollama(
        self,
        query: str,
        model_name: str,
        live_context: str,
        is_medical: bool,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> str:
        """Query local Ollama `/api/chat` for a concise, spoken-friendly response."""
        today_str = datetime.now().strftime("%A, %B %d, %Y")
        system_parts = [
            "You are VoxEdge, a helpful, calm, assistive voice assistant running locally for elderly and home users.",
            f"Today's date is {today_str}.",
            "Use prior conversation turns to understand follow-up questions and pronouns naturally.",
            "Answer in 2 to 4 clear, plain-English sentences suitable for reading aloud (no markdown bullets, asterisks, or emojis).",
        ]
        if is_medical:
            system_parts.append(
                "This is a health/medical question. Give clear general information, never diagnose, "
                "and remind the user to consult a doctor for personalized medical advice."
            )
        if live_context:
            system_parts.append(
                "Use the following live information fetched just now to answer accurately:\n" + live_context
            )

        messages: list[dict[str, str]] = [{"role": "system", "content": "\n".join(system_parts)}]
        if conversation_history:
            for turn in conversation_history:
                role = turn.get("role")
                content = turn.get("content")
                if role in ("user", "assistant") and content:
                    messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": query})

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.4},
        }

        try:
            resp = requests.post(
                f"{self.api_base}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            content = ((data.get("message") or {}).get("content") or "").strip()
            # Strip basic markdown formatting so TTS reads cleanly
            content = re.sub(r"[*_`#]+", "", content).strip()
            return content
        except Exception as exc:
            logger.warning("Ollama chat request failed: %s", exc)
            return ""

    @staticmethod
    def _ensure_medical_disclaimer(text: str, is_medical: bool) -> str:
        if not is_medical:
            return text
        lower = text.lower()
        if "doctor" in lower or "healthcare professional" in lower or "physician" in lower:
            return text
        return f"{text} {_MEDICAL_DISCLAIMER}"

    @staticmethod
    def _weather_code_text(code: int | None) -> str:
        mapping = {
            0: "Clear sky",
            1: "Mainly clear",
            2: "Partly cloudy",
            3: "Overcast",
            45: "Foggy",
            48: "Foggy",
            51: "Light drizzle",
            53: "Drizzle",
            55: "Heavy drizzle",
            61: "Light rain",
            63: "Moderate rain",
            65: "Heavy rain",
            71: "Light snow",
            80: "Rain showers",
            95: "Thunderstorm",
        }
        return mapping.get(code, "Variable conditions")

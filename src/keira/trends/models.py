from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class SampleVideo(BaseModel):
    url: str
    download_url: str | None
    views: int | None
    likes: int | None
    comments: int | None
    shares: int | None
    caption: str = ""
    subtitle: str | None = None


class TrendSignal(BaseModel):
    platform: Literal["tiktok", "instagram"]
    country: str | None
    kind: Literal["hashtag", "sound", "video"]
    key: str
    title: str
    views: int | None
    likes: int | None
    comments: int | None
    shares: int | None
    posts_7d: int | None
    growth_7d: float | None  # fraction: 0.2 = +20 %
    sample_videos: list[SampleVideo]
    seen_at: datetime


class AudioNote(BaseModel):
    name: str
    kind: Literal["speech", "music", "mixed", "none"]
    language_bound: bool


class ProductionNote(BaseModel):
    difficulty: Literal["easy", "medium", "hard"]
    technique: Literal["t2v", "i2v", "motion_transfer"]
    est_trial_usd: float


class TrendAnalysis(BaseModel):
    summary: str
    hook: str
    structure: str
    why_it_works: str
    kei_version: str
    audio: AudioNote
    production: ProductionNote
    kei_fit: Literal["low", "medium", "high"]


class TrendIdea(BaseModel):
    id: str
    title: str
    kind: str
    signals: list[TrendSignal]
    countries: list[str]
    regions: list[str]
    platforms: list[str]
    score: float
    score_parts: dict[str, float | None]
    lifecycle: Literal["rising", "peak", "declining", "unknown"]
    analysis: TrendAnalysis | None = None
    analysis_note: str | None = None
    frame_names: list[str] = []


class TrendReport(BaseModel):
    week: str
    token: str
    status: Literal["running", "done", "partial", "failed"]
    started_at: datetime
    week_started_at: datetime | None = None  # first attempt of the week; the 5 $ limit counts from here
    finished_at: datetime | None
    attempts: int
    notes: list[str]
    ideas: list[TrendIdea]
    spent_usd: float
    announced_at: datetime | None = None
    announce_pending: bool = False
    failure: str | None = None

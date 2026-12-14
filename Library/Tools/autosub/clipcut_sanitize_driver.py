#!/usr/bin/env python3
"""Produce an upload-safe desensitized deliverable by driving ClipCut directly.

This script must run under ClipCut's own interpreter (see ``sanitize_upload.py``)
because it imports the ``clipcut`` package. All detection, term extraction,
subtitle redaction and audio-mute span resolution stay in ClipCut; this driver
only sequences those calls and writes the artifacts AutoSub uploads consume.

Deliverables, all under ``<workdir>/sanitized/``:
  * pointer manifest recording ClipCut's clean-cut video path
  * ``*.sanitized.cn.srt`` / ``*.sanitized.bi.srt`` with sensitive terms starred
  * ``sanitization_report.json`` listing every segment, term and mute span
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path


def _fail(message: str) -> None:
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    sys.exit(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clipcut-root", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--subtitle", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument(
        "--action",
        default="precise_mask",
        choices=["auto", "delete", "mask", "precise_mask", "substitute"],
    )
    parser.add_argument(
        "--sensitivity",
        default=None,
        choices=["strict", "balanced", "loose"],
        help="Override ClipCut's content_filter.sensitivity for this run only",
    )
    parser.add_argument("--text-model", default=None)
    parser.add_argument("--multimodal-model", default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--remove-ads",
        action="store_true",
        help="Let ClipCut cut ads in the same pass instead of publishing them",
    )
    args = parser.parse_args()

    clipcut_root = Path(args.clipcut_root).expanduser().resolve()
    if not (clipcut_root / "clipcut").is_dir():
        _fail(f"ClipCut 源码目录无效: {clipcut_root}")
    if str(clipcut_root) not in sys.path:
        sys.path.insert(0, str(clipcut_root))

    try:
        import srt

        from clipcut.config import load_editorial_config
        from clipcut.models import TaskSelection
        from clipcut.pipeline.content_filter import (
            get_active_mask_segments,
            redact_ass_dialogue_text,
            resolve_mask_audio_spans,
            resolve_segment_action,
            resolve_segment_mask_terms,
        )
        from clipcut.pipeline.orchestrator import resolve_task_stages, run_pipeline
        from clipcut.subtitle_repair import _parse_srt, _write_srt
    except Exception as exc:  # pragma: no cover - environment problem
        _fail(f"导入 ClipCut 失败: {exc}")

    video_path = Path(args.video).expanduser()
    subtitle_path = Path(args.subtitle).expanduser()
    workdir = Path(args.workdir).expanduser()
    if not video_path.is_file():
        _fail(f"视频不存在: {video_path}")
    if not subtitle_path.is_file():
        _fail(f"字幕不存在: {subtitle_path}")

    out_dir = workdir / "sanitized"
    out_dir.mkdir(parents=True, exist_ok=True)

    # ClipCut reads strictness from its own editorial.yaml. To honour AutoSub's
    # per-run setting without editing that shared file, hand run_pipeline a
    # patched copy that differs only in the content_filter keys AutoSub owns.
    config_path = None
    if args.sensitivity:
        try:
            import yaml

            from clipcut.config import DEFAULT_CONFIG_PATH

            editorial = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) or {}
            section = editorial.setdefault("content_filter", {})
            section["cut_political_sensitive"] = True
            section["political_action"] = args.action
            section["sensitivity"] = args.sensitivity
            config_path = out_dir / "editorial.override.yaml"
            config_path.write_text(
                yaml.safe_dump(editorial, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except Exception as exc:
            _fail(f"写入 ClipCut 临时配置失败: {exc}")

    tasks = TaskSelection(
        desensitize=True,
        remove_ads=bool(args.remove_ads),
        clip=False,
    )
    derived, _render_targets = resolve_task_stages(
        tasks,
        include_render=True,
        desensitize_scope="full_video",
    )
    stages = ["ingest", *derived]

    try:
        manifest, _store = run_pipeline(
            video_path=video_path,
            subtitle_path=subtitle_path,
            manual_title=args.title or None,
            stages=stages,
            config_path=config_path,
            force_render=bool(args.force),
            fetch_online=False,
            text_model=args.text_model,
            multimodal_model=args.multimodal_model,
            tasks=tasks,
            political_action=args.action,
            desensitize_scope="full_video",
        )
    except Exception as exc:
        _fail(f"ClipCut 脱敏流水线失败: {exc}")

    cfg = load_editorial_config(config_path)
    mask_segments = get_active_mask_segments(manifest, cfg)
    audio_spans = resolve_mask_audio_spans(manifest, mask_segments)

    # A clean scan is a success, not a failure: ClipCut only renders a net version
    # when there is something to mask, so an empty cut list means the original is
    # already publishable. Callers distinguish the two via video_path being null.
    clean_output = manifest.clean_cut.output_file
    clean_path = Path(clean_output).expanduser() if clean_output else None
    if mask_segments and (clean_path is None or not clean_path.is_file()):
        _fail(
            f"命中 {len(mask_segments)} 段敏感内容但未产出净版视频"
            f"（clean_cut.output_file={clean_output or '空'}）"
        )

    # Per-segment term lists, resolved with ClipCut's own action/term logic so the
    # starred subtitles and the muted audio always agree on what was sensitive.
    segment_terms: list[dict] = []
    for seg in mask_segments:
        action = resolve_segment_action(seg, manifest, allow_mask=True, cfg=cfg)
        mode = "precise_mask" if action == "precise_mask" else "mask"
        terms_zh, terms_en = resolve_segment_mask_terms(seg, mode)
        segment_terms.append(
            {
                "cut_id": seg.cut_id,
                "kind": seg.kind,
                "action": action,
                "severity": getattr(seg, "severity", ""),
                "start_s": round(float(seg.start_s), 3),
                "end_s": round(float(seg.end_s), 3),
                "quote": getattr(seg, "quote", "") or "",
                "reason": getattr(seg, "reason", "") or "",
                "terms_zh": terms_zh,
                "terms_en": terms_en,
            }
        )

    def _redact_srt(src: Path, dst: Path) -> int:
        """Star every sensitive term inside one SRT, preserving cue timing."""
        if not src.is_file():
            return -1
        subs = _parse_srt(src)
        changed = 0
        for sub in subs:
            cue_start = sub.start.total_seconds()
            cue_end = sub.end.total_seconds()
            hitting = [
                item
                for item in segment_terms
                if min(cue_end, item["end_s"]) - max(cue_start, item["start_s"]) > 0.05
            ]
            if not hitting:
                continue
            zh_terms: list[str] = []
            en_terms: list[str] = []
            want_blanket = False
            for item in hitting:
                if item["action"] == "substitute":
                    continue
                if item["action"] == "mask" and not item["terms_zh"] and not item["terms_en"]:
                    want_blanket = True
                zh_terms.extend(item["terms_zh"])
                en_terms.extend(item["terms_en"])
            new_content = redact_ass_dialogue_text(
                sub.content,
                zh_terms,
                en_terms,
                allow_blanket=want_blanket,
            )
            if new_content != sub.content:
                sub.content = new_content
                changed += 1
        _write_srt(dst, subs)
        return changed

    stem = subtitle_path.name
    for suffix in (".srt",):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    cn_src = subtitle_path.with_name(stem.replace(".bi", "") + ".cn.srt")
    if not cn_src.is_file():
        cn_src = workdir / (stem.replace(".bi", "") + ".cn.srt")

    redacted: dict[str, object] = {}
    # With nothing flagged the original tracks are already publishable, so do not
    # emit look-alike copies that metadata generation would prefer for no reason.
    if segment_terms:
        bi_dst = out_dir / f"{stem}.sanitized.bi.srt"
        redacted["bi_srt"] = str(bi_dst)
        redacted["bi_changed_cues"] = _redact_srt(subtitle_path, bi_dst)
        if cn_src.is_file():
            cn_dst = out_dir / f"{cn_src.name[:-4]}.sanitized.cn.srt"
            redacted["cn_srt"] = str(cn_dst)
            redacted["cn_changed_cues"] = _redact_srt(cn_src, cn_dst)

    report = {
        "source_video": str(video_path),
        "source_subtitle": str(subtitle_path),
        "clean_video": str(clean_path) if clean_path else "",
        "political_action": args.action,
        "sensitivity": manifest.clean_cut.sensitivity,
        "segment_count": len(segment_terms),
        "segments": segment_terms,
        "audio_mute_spans": [
            {"start_s": round(float(s), 3), "end_s": round(float(e), 3)}
            for s, e in audio_spans
        ],
        "redacted_files": redacted,
        "clipcut_project": str(getattr(_store, "manifest_path", "") or ""),
    }
    report_path = out_dir / "sanitization_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # The AutoSub-side wrapper owns sanitized/upload_manifest.json so it can stamp
    # its own freshness markers; this driver only reports what ClipCut produced.
    print(
        "SANITIZE_RESULT "
        + json.dumps(
            {
                "ok": True,
                "video_path": str(clean_path) if clean_path else "",
                "bi_srt": redacted.get("bi_srt", ""),
                "cn_srt": redacted.get("cn_srt", ""),
                "report_path": str(report_path),
                "segment_count": len(segment_terms),
                "audio_mute_span_count": len(audio_spans),
                "source_video": str(video_path),
                "source_subtitle": str(subtitle_path),
                "project_json": str(getattr(_store, "manifest_path", "") or ""),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

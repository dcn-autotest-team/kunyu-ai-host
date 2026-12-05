# Speech / Caption Gate — 20261205_speech_gate_v5

- Status: **PASS**
- Generated: 2026-12-05T14:55:59Z
- Version: `4054c16827d08742e1c5381609584c44761c9cfe`
- Modules: 4; tests: 57
- Corpus: 177 cases in 23 categories; seeded fuzz: 200
- Elapsed: 0.273s

## Cases covered

- box-drawing diagrams: light/heavy/double/nested
- ASCII art and +---+ frames without labels
- vertical/arrow flows: 模块 → 模块 → 模块
- Markdown tables: header/data/wide/no-header
- code fences: python/bash/json/html/svg/mermaid/plantuml/graphviz/unclosed
- HTML/SVG/table/script tags
- LaTeX inline/block
- partial reveal markers: - / ## / > / ```
- mixed prose + diagram/table/code
- labels >4 or >40 chars -> fallback
- bidi/zero-width/emoji/control chars
- XSS-ish text and raw tags
- large ASCII art bounded output
- seeded fuzz: 200 random token combinations
- plain prose unchanged (no false positives)
- put_msg_txt keeps original _display_text for host_log/minutes

## Corpus matrix

| Category | Cases |
|---|---:|
| box_unicode | 7 |
| ascii_art | 5 |
| flow_ascii | 12 |
| tables | 9 |
| code | 13 |
| mermaid | 11 |
| html | 9 |
| latex | 4 |
| partial | 16 |
| unicode_control | 7 |
| mixed | 5 |
| adversarial | 7 |
| long | 3 |
| negative | 5 |
| unicode_diagram | 7 |
| fullwidth_tables | 2 |
| mermaid_exotic | 13 |
| data_blobs | 7 |
| indented_code | 3 |
| urls_shortcodes | 4 |
| html_malformed | 14 |
| markdown | 13 |
| user_reported | 1 |

## Results

| Module/test | Status |
|---|---|
| test_ascii_art_without_labels_falls_back (tests.test_speech_gate.SpeechGateTest) | ok |
| test_bidi_zero_width_emoji_are_stripped (tests.test_speech_gate.SpeechGateTest) | ok |
| test_box_variants_never_leak (tests.test_speech_gate.SpeechGateTest) | ok |
| test_code_fences_all_languages_are_not_read (tests.test_speech_gate.SpeechGateTest) | ok |
| test_corpus_diversity_and_no_leaks (tests.test_speech_gate.SpeechGateTest) | ok |
| test_corpus_is_idempotent (tests.test_speech_gate.SpeechGateTest) | ok |
| test_data_and_logs_are_announced_not_read (tests.test_speech_gate.SpeechGateTest) | ok |
| test_html_and_svg_are_not_spoken (tests.test_speech_gate.SpeechGateTest) | ok |
| test_known_alt_outputs (tests.test_speech_gate.SpeechGateTest) | ok |
| test_large_ascii_art_is_bounded (tests.test_speech_gate.SpeechGateTest) | ok |
| test_latex_is_not_read_as_dollar (tests.test_speech_gate.SpeechGateTest) | ok |
| test_long_labels_fall_back (tests.test_speech_gate.SpeechGateTest) | ok |
| test_mixed_prose_keeps_text_and_summarises_block (tests.test_speech_gate.SpeechGateTest) | ok |
| test_negative_controls_are_not_over_normalized (tests.test_speech_gate.SpeechGateTest) | ok |
| test_partial_reveal_markers_are_removed (tests.test_speech_gate.SpeechGateTest) | ok |
| test_plain_prose_is_untouched (tests.test_speech_gate.SpeechGateTest) | ok |
| test_put_msg_txt_keeps_original_display_text (tests.test_speech_gate.SpeechGateTest) | ok |
| test_seeded_fuzz_never_leaks (tests.test_speech_gate.SpeechGateTest) | ok |
| test_streaming_chunks_never_leak (tests.test_speech_gate.SpeechGateTest) | ok |
| test_streaming_prefixes_never_leak (tests.test_speech_gate.SpeechGateTest) | ok |
| test_table_variants_never_leak_pipes (tests.test_speech_gate.SpeechGateTest) | ok |
| test_unclosed_code_fence_is_announced_not_read (tests.test_speech_gate.SpeechGateTest) | ok |
| test_user_reported_kuntai_intro_is_spoken_as_prose (tests.test_speech_gate.SpeechGateTest) | ok |
| test_caption_text_normalizes_display_markup (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_caption_text_strips_box_drawing (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_diagram_uses_alt_summary_and_keeps_caption_labels (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_keeps_plain_text_untouched (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_mermaid_and_vertical_flow_become_spoken_sequence (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_mixed_prose_and_code_keeps_prose (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_put_msg_txt_queues_cleaned_text_and_keeps_display_text (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_removes_backticks_and_strikethrough (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_removes_bold_markers (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_removes_heading_and_quote_prefix (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_table_summary_and_caption (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_unparseable_diagram_falls_back_and_caption_is_empty (tests.test_tts_markdown_clean.CleanTtsTextTest) | ok |
| test_box_drawing_diagram_keeps_labels (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_code_block_is_not_rendered_in_caption (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_heading_gets_separator (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_headings_lists_rules_and_emoji_are_stripped (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_latin_words_are_not_split (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_markdown_is_stripped (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_partial_reveal_markers_are_not_shown (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_table_is_flat_text (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_wrap_keeps_two_lines_and_subtitle_rules (tests.test_caption_text_js.CaptionTextJsTest) | ok |
| test_ai_state_machine (tests.test_caption_static.CaptionStaticTest) | ok |
| test_bigscreen_enter_redraws_current_subtitle (tests.test_caption_static.CaptionStaticTest) | ok |
| test_caption_font_size_fixed_and_no_balance (tests.test_caption_static.CaptionStaticTest) | ok |
| test_caption_is_shared_between_normal_and_fullscreen (tests.test_caption_static.CaptionStaticTest) | ok |
| test_caption_partial_is_aria_hidden (tests.test_caption_static.CaptionStaticTest) | ok |
| test_caption_slot_ids_exist (tests.test_caption_static.CaptionStaticTest) | ok |
| test_caption_uses_plain_text_engine (tests.test_caption_static.CaptionStaticTest) | ok |
| test_fullscreen_caption_dock_above_overlay (tests.test_caption_static.CaptionStaticTest) | ok |
| test_scroll_respects_user (tests.test_caption_static.CaptionStaticTest) | ok |
| test_transcript_accessibility (tests.test_caption_static.CaptionStaticTest) | ok |
| test_transcript_is_incremental (tests.test_caption_static.CaptionStaticTest) | ok |
| test_transcript_keeps_full_count (tests.test_caption_static.CaptionStaticTest) | ok |
| test_user_channel_reaches_stage_caption (tests.test_caption_static.CaptionStaticTest) | ok |

## Notes

- No NPU/TTS/LLM services are used; safe during a live meeting.
- Failure means a drawing/markup token leaked to TTS or caption.
- Original rich text is preserved in host_log/minutes by put_msg_txt.

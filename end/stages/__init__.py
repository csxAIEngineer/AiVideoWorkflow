"""Stateless stage craft clusters split out of end/stage_runner.py (AR-03, batch 4).

- feed_format: feed/H3 duration and section formatting.
- voiceover: dialogue/voiceover rewriting.
- previs: previs markdown normalization and board richness checks.

end/stage_runner.py re-exports every moved symbol, so existing imports and
patch("end.stage_runner.*") targets keep working unchanged.
"""

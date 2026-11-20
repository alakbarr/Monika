# ==============================================================================
# File: analysis/macro_pipeline_plugin.py
# ==============================================================================

"""
Canonical re-export shim for MacroToAssetPipeline.
Unified implementation lives in `monika.application.plugins.analysis_pipelines.macro_to_asset.macro_to_asset_pipeline`.
"""

from monika.application.plugins.analysis_pipelines.macro_to_asset.macro_to_asset_pipeline import (
    MacroToAssetPipeline,
)

__all__ = ["MacroToAssetPipeline"]

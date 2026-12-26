"""Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) UI Host package."""

from .panel_map import PANEL_MAPS, get_panel_map, ModelPanelMap
from .audio_io import AudioHost, KarplusStrongGuitarLoop

__all__ = [
    "PANEL_MAPS",
    "get_panel_map",
    "ModelPanelMap",
    "AudioHost",
    "KarplusStrongGuitarLoop",
]

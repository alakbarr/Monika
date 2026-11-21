# ==============================================================================
# File: telegram_bot/topic_manager.py
# ==============================================================================

"""Thin interface facade re-exporting TopicManager from application.services.topic_binding_service."""

from monika.application.services.topic_binding_service import TopicManager

__all__ = ["TopicManager"]

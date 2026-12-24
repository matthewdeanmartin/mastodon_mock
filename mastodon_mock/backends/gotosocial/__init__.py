"""Experimental GoToSocial client API for local integration tests."""

from .app import create_app
from .storage import Config

__all__ = ["Config", "create_app"]

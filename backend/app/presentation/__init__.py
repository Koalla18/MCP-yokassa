"""Presentation layer: thin HTTP API and standalone headless CLI."""

from .http import create_http_app

__all__ = ["create_http_app"]

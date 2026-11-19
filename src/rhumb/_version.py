"""Single source of truth for the package version.

Kept separate from ``rhumb/__init__.py`` so query modules can import it without
creating an import cycle through the public API.
"""

__version__ = "0.1.0"

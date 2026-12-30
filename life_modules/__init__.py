"""Mochi Life Modules: Modish work shifts, weekly review, expenses, and habits.

All user data is stored as Markdown inside the configured Obsidian vault
(default ``~/Mochi Brain``, overridable via ``MOCHI_OBSIDIAN_VAULT`` or
``obsidian_vault_path`` in ``config/api_keys.json``). Nothing is stored in the
repository and no personal values are logged.
"""
from life_modules.storage import resolve_vault_root

__all__ = ["resolve_vault_root"]

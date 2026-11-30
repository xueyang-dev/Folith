"""0.8.5 user-visible (UV) before/after measurement kit.

The kit compares two commits (or two frozen builds) on the same machine with
synthetic data only.  It is a tool, not product code: every measurement lives
in its own temporary worktree with its own data / settings / log directories,
and the entry point is :mod:`scripts.uv.run_uv`.

Modules are prefixed ``uv_`` so a subprocess running inside a target worktree
can import the kit's helpers without shadowing that worktree's own modules.
"""

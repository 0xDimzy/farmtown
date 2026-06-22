#!/usr/bin/env python3
"""
solver_factory.py — Pluggable Turnstile solver dispatcher.

Reads SOLVER_PROVIDER from env and dispatches to the right provider:
  - "anticaptcha" → anticaptcha_solver (api.anti-captcha.com, $0.002/solve)
  - "2captcha"    → twocaptcha_solver    (api.2captcha.com,   $0.002/solve)
  - "none" / ""   → no solver (signup will fail on captcha; not recommended)

Both providers expose identical APIs (get_balance, solve_turnstile) so the
factory can swap them transparently. Add a new provider by:
  1. Writing <name>_solver.py with same get_balance() + solve_turnstile()
  2. Adding the env mapping in PROVIDERS below

Usage:
  from solver_factory import get_solver

  solver = get_solver()  # reads SOLVER_PROVIDER from env
  if solver is None:
      print("no solver configured")
      return
  token = solver.solve(api_key, website_url, website_key)
"""

import os
import importlib


class Solver:
    """Adapter that exposes one provider as a uniform interface."""

    def __init__(self, name, module):
        self.name = name
        self._module = module

    def get_balance(self, api_key):
        return self._module.get_balance(api_key)

    def solve(self, api_key, website_url, website_key,
              poll_interval=5.0, max_wait=120.0):
        return self._module.solve_turnstile(
            api_key=api_key,
            website_url=website_url,
            website_key=website_key,
            poll_interval=poll_interval,
            max_wait=max_wait,
        )

    def __repr__(self):
        return f"<Solver {self.name}>"


# Map provider name → (module_name, env_key_for_api_key)
PROVIDERS = {
    "anticaptcha": ("anticaptcha_solver", "ANTICAPTCHA_API_KEY"),
    "2captcha":    ("twocaptcha_solver",   "TWOCAPTCHA_API_KEY"),
}


def get_solver(provider_name=None):
    """Return a Solver instance, or None if disabled.

    Args:
        provider_name: override SOLVER_PROVIDER env (default: read env)

    Returns:
        Solver or None if SOLVER_PROVIDER is "none"/""/unset
    """
    name = (provider_name or os.environ.get("SOLVER_PROVIDER", "")).strip().lower()
    if not name or name in ("none", "off", "false", "no", "disabled"):
        return None

    if name not in PROVIDERS:
        valid = ", ".join(sorted(PROVIDERS.keys()))
        raise ValueError(
            f"Unknown SOLVER_PROVIDER='{name}'. Valid: {valid}, none"
        )

    module_name, api_key_env = PROVIDERS[name]
    try:
        module = importlib.import_module(module_name)
    except ImportError as e:
        raise ImportError(
            f"Cannot import {module_name}.py — file missing or broken: {e}"
        )

    return Solver(name=name, module=module)


def get_api_key(provider_name=None):
    """Read API key for the active provider from env. Returns '' if unset."""
    name = (provider_name or os.environ.get("SOLVER_PROVIDER", "")).strip().lower()
    env_var = PROVIDERS.get(name, (None, ""))[1]
    return os.environ.get(env_var, "").strip()


if __name__ == "__main__":
    # CLI: list available providers + active config
    solver = get_solver()
    if solver is None:
        print("No solver configured (SOLVER_PROVIDER unset or 'none')")
    else:
        api_key = get_api_key()
        print(f"Active provider: {solver.name}")
        print(f"API key env:     {PROVIDERS[solver.name][1]}")
        print(f"API key set:     {'yes (' + api_key[:8] + '...)' if api_key else 'NO'}")
        if api_key:
            try:
                bal = solver.get_balance(api_key)
                print(f"Balance:         ${bal:.4f}")
            except Exception as e:
                print(f"Balance check:   FAILED — {e}")
    print(f"\nAvailable providers: {', '.join(sorted(PROVIDERS.keys()))}")

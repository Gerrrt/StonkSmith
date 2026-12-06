# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Every number read out of the config is finite, or it is refused.

Pentest finding I-01 (docs/pentest-report.md). ``float()`` accepts "nan", "inf"
and "-infinity", and "1e400" overflows to inf instead of raising. Four getters
-- the TSP unit count and contribution percentages, the manual accounts and
their deposits, and the brief's smallest-position floor -- took whatever
``float()`` gave them. A NaN unit count does not fail anywhere: it values the
TSP account at nan, the portfolio total with it, and the brief prints the word.
``nan < 0`` is False, so the sign checks those getters did have could not see
it either.

The fix is one helper, ``etc.config.finite()``, that raises ValueError for a
number that is not one. Every getter already had a path for a typo, so a
non-finite figure now takes exactly that path: refused, defaulted or reported,
whichever "abc" in the same place gets.

The per-getter cases below pin the behaviour. The last test pins the structure:
no bare ``float()`` is left in ``etc/config.py`` outside the helper, so the
next numeric getter cannot reopen this by being written the obvious way.
"""

import ast
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import stonksmith.etc.config as etc_config
from package_tree import PACKAGE
from stonksmith.etc.config import (
    DEFAULT_FEE_FLAG,
    finite,
    get_account_costs,
    get_alerts,
    get_allocation_targets,
    get_brief_min_position,
    get_drift_band,
    get_expense_ratios,
    get_fee_flag,
    get_manual_accounts,
    get_manual_contributions,
    get_retirement,
    get_tsp_contributions,
    get_tsp_units,
)

#: Every spelling float() reads as something that is not a finite number. The
#: case and sign variants are there because float() is case-insensitive and a
#: check written as `raw == "nan"` would miss most of them.
HOSTILE: tuple[str, ...] = (
    "nan",
    "NaN",
    "-nan",
    "inf",
    "-inf",
    "Infinity",
    "+infinity",
    "1e400",
    "-1e400",
)


@contextmanager
def config_of(body: str) -> Iterator[None]:
    """
    Point etc.config at a throwaway config file holding exactly ``body``.

    :param body: The config file contents to read
    """

    with tempfile.TemporaryDirectory() as home:
        path = Path(home) / "stonksmith.conf"
        path.write_text(data=body)

        with patch.object(etc_config, "user_cfg_path", path):
            etc_config.reset_config_cache()

            try:
                yield

            finally:
                etc_config.reset_config_cache()


class TheHelper(unittest.TestCase):
    """finite() is float() with the non-finite answers turned into ValueError."""

    def test_a_finite_number_reads_as_float_reads_it(self) -> None:
        for text in ("0", "-0.5", "1e300", " 12.25 ", "3_000"):
            with self.subTest(text=text):
                self.assertEqual(finite(text), float(text))

    def test_every_non_finite_spelling_is_a_value_error(self) -> None:
        for text in HOSTILE:
            with self.subTest(text=text), self.assertRaises(ValueError):
                finite(text)

    def test_a_typo_is_still_a_value_error(self) -> None:
        with self.assertRaises(ValueError):
            finite("abc")


class TheGettersThatTookFloatsAsGiven(unittest.TestCase):
    """The four getters the finding named, each refusing a non-finite figure."""

    def test_tsp_units_are_unset_rather_than_nan(self) -> None:
        for text in HOSTILE:
            with self.subTest(text=text), config_of(f"[TSP]\nunits = {text}\n"):
                units, _ = get_tsp_units()
                self.assertIsNone(units)

    def test_tsp_contributions_are_unreadable_rather_than_nan(self) -> None:
        for text in HOSTILE:
            body = (
                f"[TSP]\nmember_contribution = {text}%\nagency_contribution = {text}\n"
            )
            with self.subTest(text=text), config_of(body):
                self.assertEqual(get_tsp_contributions(), (None, None))

    def test_a_manual_unit_count_or_cost_that_is_not_finite_is_refused(
        self,
    ) -> None:
        for text in HOSTILE:
            for line in (
                f"Acct | VTI | {text} | 2026-01-01",
                f"Acct | VTI | 10 | 2026-01-01 | {text}",
            ):
                body = f"[MANUAL]\naccounts =\n    {line}\n"
                with self.subTest(line=line), config_of(body):
                    accounts, refused = get_manual_accounts()
                    self.assertEqual(accounts, [])
                    self.assertEqual(refused, [line])

    def test_a_manual_deposit_that_is_not_finite_is_refused(self) -> None:
        for text in HOSTILE:
            line = f"Acct | {text} | 15"
            body = f"[MANUAL]\ncontributions =\n    {line}\n"
            with self.subTest(text=text), config_of(body):
                found, refused = get_manual_contributions()
                self.assertEqual(found, {})
                self.assertEqual(refused, [line])

    def test_the_min_position_floor_falls_back_rather_than_hiding_everything(
        self,
    ) -> None:
        # inf as a floor hides every row in the holdings table; -inf and nan
        # each compare in ways nobody meant. All three are a typo, so all
        # three answer the default.
        for text in HOSTILE:
            with (
                self.subTest(text=text),
                config_of(f"[BRIEF]\nmin_position = {text}\n"),
            ):
                self.assertEqual(get_brief_min_position(), 1.0)

    def test_the_min_position_floor_still_reads_a_real_figure(self) -> None:
        with config_of("[BRIEF]\nmin_position = 0\n"):
            self.assertEqual(get_brief_min_position(), 0.0)

        with config_of("[BRIEF]\nmin_position = 25.5\n"):
            self.assertEqual(get_brief_min_position(), 25.5)


class TheGettersThatAlreadyCheckedStillDo(unittest.TestCase):
    """
    The getters that had their own isfinite() test now rely on the helper.

    Pinned so moving them onto finite() did not quietly drop a refusal.
    """

    def test_thresholds_fall_back_to_their_defaults(self) -> None:
        for text in HOSTILE:
            body = f"[ALLOCATION]\ndrift_band = {text}\n[FEES]\nflag_above = {text}\n"
            with self.subTest(text=text), config_of(body):
                self.assertEqual(get_drift_band(), 5.0)
                self.assertEqual(get_fee_flag(), DEFAULT_FEE_FLAG)

    def test_list_valued_figures_are_refused_and_reported(self) -> None:
        for text in HOSTILE:
            body = (
                f"[FEES]\nexpense_ratios =\n    VTI = {text}\n"
                f"[ALLOCATION]\ntargets =\n    US Stock = {text}\n"
                f"[ACCOUNTS]\ncost_basis =\n    Acct = {text}\n"
            )
            with self.subTest(text=text), config_of(body):
                for getter in (
                    get_expense_ratios,
                    get_allocation_targets,
                    get_account_costs,
                ):
                    found, refused = getter()
                    self.assertEqual(found, {}, getter.__name__)
                    self.assertEqual(len(refused), 1, getter.__name__)

    def test_retirement_and_alert_figures_are_reported_and_defaulted(self) -> None:
        for text in HOSTILE:
            body = (
                "[RETIREMENT]\nretire_on = 2031-06-01\n"
                f"raise_percent = {text}\nreturn_percent = {text}\n"
                f"monthly_contribution = {text}\n"
                f"disability_percent = {text}\n"
                f"[ALERTS]\nportfolio_move = {text}\nstale_days = {text}\n"
            )
            with self.subTest(text=text), config_of(body):
                settings, problems = get_retirement()
                assert settings is not None
                self.assertEqual(settings.raise_percent, 3.0)
                self.assertEqual(settings.return_percent, 6.0)
                self.assertEqual(settings.monthly_contribution, 0.0)
                self.assertIsNone(settings.disability_percent)
                self.assertTrue(
                    any("disability_percent" in problem for problem in problems)
                )

                alerts, alert_problems = get_alerts()
                self.assertEqual(alerts.portfolio_move, 3.0)
                self.assertEqual(alerts.stale_days, 7)
                self.assertEqual(len(alert_problems), 2)


class NoBareFloatIsLeft(unittest.TestCase):
    """The structural half: config.py reads numbers through finite() alone."""

    def test_config_calls_float_only_inside_finite(self) -> None:
        source: Path = PACKAGE / "etc" / "config.py"
        self.assertTrue(source.is_file(), source)

        tree: ast.Module = ast.parse(source.read_text())
        helper: ast.FunctionDef = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "finite"
        )
        inside_helper: set[int] = {id(node) for node in ast.walk(helper)}

        offenders: list[int] = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "float"
            and id(node) not in inside_helper
        ]
        offenders += [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "getfloat"
        ]

        # Guard against the walk going stale: the helper itself must be seen
        # calling float(), or "no offenders" proves nothing.
        self.assertTrue(
            any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "float"
                for node in ast.walk(helper)
            )
        )
        self.assertEqual(
            offenders,
            [],
            "read numbers with finite(); float() and getfloat() accept nan and inf",
        )


if __name__ == "__main__":
    unittest.main()

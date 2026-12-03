# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas de la ejecución oneshot de compensaciones."""

from __future__ import annotations

from cacao_accounting_modulo_evershop.compensation_worker import run


def test_worker_compensaciones_sin_conexiones_activas(app, capsys) -> None:
    assert run(app) == 0
    assert "no hay conexiones activas" in capsys.readouterr().out

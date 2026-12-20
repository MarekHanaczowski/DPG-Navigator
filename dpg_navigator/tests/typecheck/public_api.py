# mypy: warn-unused-ignores
"""Static checks of the public API's types. mypy checks this module; nothing runs it.

``[tool.mypy]`` covers ``dpg_navigator/tests/typecheck/`` (the rest of the
tests are excluded). Calls that must type-check are written plainly. Calls
that must be rejected carry a ``# type: ignore[code]``; with
``warn-unused-ignores`` an ignore that stops being needed is an error, so a
signature that starts accepting them fails the mypy gate too.
"""

from __future__ import annotations

from dpg_navigator import DialogConfig, DialogMode, FileDialog, SelectionCallback


def on_select(selected_files: list[str]) -> None:
    """The README's callback: the parameter is not named ``paths``."""


def on_paths(paths: list[str]) -> None:
    """A callback whose parameter matches the protocol's name."""


def wrong_argument(path: str) -> None:
    """Takes one path, not the list the dialog passes."""


def _accepted_callbacks() -> None:
    callback: SelectionCallback = on_select
    callback = on_paths
    callback = lambda files: None  # noqa: E731
    FileDialog(callback=callback)
    FileDialog(callback=on_select).change_callback(on_paths)


def _accepted_constructions() -> None:
    config = DialogConfig(title="Pick", mode=DialogMode.OPEN_DIRS)
    FileDialog()
    FileDialog(on_select)
    FileDialog(config)
    FileDialog(config, on_select)
    FileDialog(config=config, callback=on_select)
    FileDialog(callback=on_select, title="Pick", modal=False)
    FileDialog(on_select, title="Pick")


def _rejected() -> None:
    config = DialogConfig()
    _: SelectionCallback = wrong_argument  # type: ignore[assignment]
    FileDialog(callback=wrong_argument)  # type: ignore[call-overload]
    FileDialog(on_select, config)  # type: ignore[call-overload]
    FileDialog(on_select, on_paths)  # type: ignore[call-overload]
    FileDialog("not callable")  # type: ignore[call-overload]
    FileDialog(config=config, modal=False)  # type: ignore[call-overload]
    FileDialog(config, modal=False)  # type: ignore[call-overload]

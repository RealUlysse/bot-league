"""Exécution des bots, avec isolation optionnelle en sous-process.

- ``InProcessRunner`` : appel direct, protégé par un timeout ``SIGALRM``. Rapide,
  mais un segfault ou un blocage hors Python tue le moteur.
- ``SubprocessRunner`` : chaque appel tourne dans un processus séparé (spawn),
  avec timeout et état du bot synchronisé. Plus lent, mais isolé.
"""

from __future__ import annotations

import importlib
import importlib.util
import multiprocessing
import pickle
import signal
import sys
import traceback
from typing import Any, Callable

from .network import block_network


class CallTimeout(TimeoutError):
    pass


class InProcessRunner:
    def call(
        self,
        fn: Callable[[Any], Any],
        ctx: Any,
        timeout_s: int,
        default: Any = None,
    ) -> Any:
        def _handler(_signum, _frame):
            raise CallTimeout(f"timeout after {timeout_s}s")

        previous = signal.signal(signal.SIGALRM, _handler)
        signal.setitimer(signal.ITIMER_REAL, timeout_s)
        # No bot gets the network, whatever it does with its call: the snapshot
        # in ctx.data_path is the whole world.
        block_network()
        try:
            return fn(ctx)
        except CallTimeout:
            return default
        except Exception:
            # A bot that raises is skipped for this call, as documented: the
            # engine must not die because someone else's code has a bug.
            traceback.print_exc()
            return default
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


def _picklable_state(bot: Any) -> dict[str, Any]:
    """État simple du bot, sans connexion SQLite ni cache volumineux."""
    state: dict[str, Any] = {}
    for key, value in bot.__dict__.items():
        if key in {"_snapshot", "_rank"}:
            continue
        try:
            pickle.dumps(value)
        except Exception:
            continue
        state[key] = value
    return state


def _worker(conn, module: str, qualname: str, method: str, state: dict, ctx: Any) -> None:
    block_network()
    try:
        target = importlib.import_module(module)
        for part in qualname.split("."):
            target = getattr(target, part)
        bot = target()
        for key, value in state.items():
            setattr(bot, key, value)
        result = getattr(bot, method)(ctx)
        conn.send(("ok", result, _picklable_state(bot)))
    except BaseException:  # noqa: BLE001 - on renvoie l'erreur au parent
        conn.send(("error", traceback.format_exc()))
    finally:
        conn.close()


class SubprocessRunner:
    def __init__(self, start_method: str = "spawn"):
        self._context = multiprocessing.get_context(start_method)

    @staticmethod
    def _importable(module: str) -> bool:
        try:
            return importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            return False

    def call(
        self,
        fn: Callable[[Any], Any],
        ctx: Any,
        timeout_s: int,
        default: Any = None,
    ) -> Any:
        bot = getattr(fn, "__self__", None)
        if bot is None:
            return InProcessRunner().call(fn, ctx, timeout_s, default)

        module = type(bot).__module__
        qualname = type(bot).__qualname__
        if not self._importable(module):
            # Bots définis dans un script/test non importable : repli in-process.
            return InProcessRunner().call(fn, ctx, timeout_s, default)

        state = _picklable_state(bot)
        receiver, sender = self._context.Pipe(duplex=False)
        process = self._context.Process(
            target=_worker,
            args=(sender, module, qualname, fn.__name__, state, ctx),
            daemon=True,
        )
        process.start()
        sender.close()
        try:
            if not receiver.poll(timeout_s):
                return default
            message = receiver.recv()
            if not message or message[0] != "ok":
                if message and len(message) > 1:
                    print(message[1], file=sys.stderr)
                return default
            _, result, new_state = message
            for key, value in new_state.items():
                setattr(bot, key, value)
            if hasattr(bot, "_rank"):
                bot._rank = None  # le cache a vécu dans le sous-process
            return result
        except (EOFError, OSError, pickle.PickleError):
            return default
        finally:
            if process.is_alive():
                process.terminate()
            process.join()
            receiver.close()

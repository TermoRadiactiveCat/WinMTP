"""
Выделенный фоновый COM-поток (MTA) для потокобезопасной работы с WPD
и защиты от зависаний при обрыве USB-соединения.
"""

import concurrent.futures
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple, TypeVar

import comtypes
import comtypes.client

from ..code.exceptions import MTPTimeoutError, WPDNotAvailableError

_T = TypeVar("_T")

_THREAD_PREFIX = "WinMTPWorker"

_COM_LOCK = threading.Lock()
_COM_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix=_THREAD_PREFIX,
)

# Флаг зависшего COM-потока: предотвращает выстраивание очереди ожиданий,
# если предыдущая операция зависла из-за отключения кабеля или сбоя драйвера.
_COM_STUCK = False
_COM_STUCK_AT = 0.0
_STUCK_COOLDOWN_SEC = 15.0

wpd_api = None
wpd_types = None
WPD_AVAILABLE = False

_thread_state = threading.local()


def _load_wpd_modules() -> Tuple[object, object]:
    """
    Генерирует и загружает обертки PortableDeviceApiLib и PortableDeviceTypesLib.
    При повреждении кэша comtypes автоматически пересоздает директорию генерации.
    """
    gen_dir = Path(tempfile.gettempdir()) / "winmtp_comtypes_gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    comtypes.client.gen_dir = str(gen_dir)

    for attempt in range(2):
        try:
            comtypes.client.GetModule("PortableDeviceApi.dll")
            comtypes.client.GetModule("PortableDeviceTypes.dll")
            import comtypes.gen.PortableDeviceApiLib as _api
            import comtypes.gen.PortableDeviceTypesLib as _types

            return _api, _types
        except Exception:
            if attempt == 0:
                try:
                    shutil.rmtree(gen_dir, ignore_errors=True)
                    gen_dir.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            else:
                raise
    raise RuntimeError("Failed to load WPD COM modules")


def _init_wpd_in_worker() -> bool:
    """Инициализирует MTA COM и модули WPD в текущем рабочем потоке."""
    global wpd_api, wpd_types, WPD_AVAILABLE

    if getattr(_thread_state, "initialized", False):
        return WPD_AVAILABLE

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        try:
            comtypes.CoInitialize()
        except OSError:
            pass

    try:
        if wpd_api is None or wpd_types is None:
            _api, _types = _load_wpd_modules()
            wpd_api = _api
            wpd_types = _types
        WPD_AVAILABLE = True
    except Exception:
        wpd_api = None
        wpd_types = None
        WPD_AVAILABLE = False

    _thread_state.initialized = True
    return WPD_AVAILABLE


def ensure_wpd_initialized() -> bool:
    """
    Гарантирует, что COM-поток инициализирован и WPD API доступен.
    Возвращает True, если WPD работает, иначе False.
    """
    try:
        return run_in_com_thread(_init_wpd_in_worker, timeout=15.0)
    except Exception:
        return False


def get_wpd_libs():
    """Возвращает кортеж (wpd_api, wpd_types) или выбрасывает WPDNotAvailableError."""
    if not _init_wpd_in_worker() or wpd_api is None or wpd_types is None:
        raise WPDNotAvailableError(
            "Windows Portable Devices (WPD) API is not available on this system"
        )
    return wpd_api, wpd_types


def run_in_com_thread(
    func: Callable[[], _T],
    timeout: Optional[float] = None,
) -> _T:
    """
    Выполняет переданную функцию в выделенном MTA COM-потоке и возвращает результат.
    При превышении таймаута помечает зависший поток и пересоздает пул.
    """
    global _COM_EXECUTOR, _COM_STUCK, _COM_STUCK_AT

    # Если вызов уже происходит из нашего COM-потока — выполняем напрямую без дедлока
    if threading.current_thread().name.startswith(_THREAD_PREFIX):
        _init_wpd_in_worker()
        return func()

    if _COM_STUCK:
        if time.monotonic() - _COM_STUCK_AT < _STUCK_COOLDOWN_SEC:
            raise MTPTimeoutError(
                "MTP device is not responding (previous COM operation hung)"
            )
        _COM_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=_THREAD_PREFIX,
        )
        _COM_STUCK = False

    def _wrapper() -> _T:
        _init_wpd_in_worker()
        return func()

    lock_timeout = timeout if timeout is not None else 30.0
    if not _COM_LOCK.acquire(timeout=lock_timeout):
        raise MTPTimeoutError("MTP device is not responding (COM lock timeout)")

    try:
        future = _COM_EXECUTOR.submit(_wrapper)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            _COM_STUCK = True
            _COM_STUCK_AT = time.monotonic()
            _COM_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=_THREAD_PREFIX,
            )
            raise MTPTimeoutError("MTP device operation timed out")
    finally:
        _COM_LOCK.release()


def reset_com_thread() -> None:
    """
    Принудительно сбрасывает зависший COM-поток и пересоздает исполнитель.
    Полезно вызывать при получении события отключения/переподключения USB-устройства.
    """
    global _COM_EXECUTOR, _COM_STUCK, _COM_STUCK_AT

    _COM_STUCK = False
    _COM_STUCK_AT = 0.0
    _COM_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix=_THREAD_PREFIX,
    )
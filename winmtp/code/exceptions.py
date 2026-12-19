"""
Иерархия исключений библиотеки winmtp.
"""

from typing import Optional


class MTPError(OSError):
    """
    Базовое исключение для всех ошибок при работе с MTP/WPD-устройствами.
    Наследуется от OSError для совместимости с кодом, ожидающим стандартные
    ошибки ввода-вывода и файловой системы.
    """

    def __init__(self, message: str, hresult: Optional[int] = None) -> None:
        self.hresult = hresult
        if hresult is not None:
            formatted = f"{message} (HRESULT: 0x{hresult & 0xFFFFFFFF:08X})"
        else:
            formatted = message
        super().__init__(formatted)


class WPDNotAvailableError(MTPError):
    """
    Подсистема Windows Portable Devices (WPD) недоступна в системе
    (например, отсутствует PortableDeviceApi.dll в редакциях Windows Server
    или Windows N без установленного Media Feature Pack).
    """


class MTPDeviceNotFoundError(MTPError):
    """
    Указанное MTP-устройство не найдено среди подключенных
    или было физически отключено во время выполнения операции.
    """


class MTPPathNotFoundError(MTPError, FileNotFoundError):
    """
    Файл, папка или хранилище по указанному пути на MTP-устройстве не существуют.
    """


class MTPFileExistsError(MTPError, FileExistsError):
    """
    Целевой файл или папка уже существуют на MTP-устройстве
    (выбрасывается при overwrite=False или exist_ok=False).
    """


class MTPDeviceLockedError(MTPError, PermissionError):
    """
    Устройство заблокировано экраном или находится в режиме 'Только зарядка',
    из-за чего хранилище недоступно для чтения и записи.
    """


class MTPPermissionError(MTPError, PermissionError):
    """
    Устройство отклонило операцию из-за нехватки прав или защиты от записи
    (например, системная папка или защищенный от удаления объект).
    """


class MTPTimeoutError(MTPError, TimeoutError):
    """
    MTP-устройство перестало отвечать в течение заданного времени.
    Фоновый COM-поток автоматически помечен как зависший и пересоздан.
    """


class MTPCancelledError(MTPError):
    """
    Операция передачи или удаления файлов была прервана пользователем
    через функцию обратного вызова cancel_check.
    """
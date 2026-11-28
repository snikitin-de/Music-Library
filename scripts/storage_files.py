"""Explicit, previewed operations on configured Quarantine and Trash folders.

This module never scans a music library, deletes directories, or updates reports.
The caller supplies storage roots and a durable audit-log callback and serializes
mutations. A preview token binds confirmation to the exact file and destination.
"""
from __future__ import annotations

import hashlib
import errno
import json
import os
import re
import shutil
import stat
from pathlib import Path, PureWindowsPath

try:
    import storage_posix
except ImportError:
    storage_posix = None


WINDOWS_DELETION_SUPPORTED = os.name == 'nt'


class _WindowsFileLease:
    """Hold an immutable file and its directory chain; delete by handle only.

    Denying write/delete sharing prevents file replacement, content changes and
    ancestor rename/reparse changes between verification and file disposition.
    An unsupported filesystem, API, or existing conflicting handle fails closed.
    """
    def __init__(self, path, root, expected=None, *, create=False, directory=False):
        self.path, self.root, self.expected = path, root, expected
        self.created = create
        self.directory = directory
        self._directory_handle = None
        self._handles = []
        self._fd = None

    def __enter__(self):
        if not WINDOWS_DELETION_SUPPORTED:
            raise RuntimeError('Безопасное удаление по дескриптору поддерживается только в Windows.')
        import ctypes
        import msvcrt
        from ctypes import wintypes
        self._ctypes = ctypes
        self._api = ctypes.WinDLL('kernel32', use_last_error=True)
        self._api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                         wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                         wintypes.HANDLE]
        self._api.CreateFileW.restype = wintypes.HANDLE
        self._api.CloseHandle.argtypes = [wintypes.HANDLE]
        self._api.CloseHandle.restype = wintypes.BOOL
        self._api.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                                       wintypes.DWORD, wintypes.DWORD]
        self._api.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        self._api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                        wintypes.LPVOID, wintypes.DWORD]
        self._api.SetFileInformationByHandle.restype = wintypes.BOOL
        self._api.SetFileTime.argtypes = [wintypes.HANDLE, wintypes.LPVOID,
                                          wintypes.LPVOID, wintypes.LPVOID]
        self._api.SetFileTime.restype = wintypes.BOOL
        class HandleInfo(ctypes.Structure):
            _fields_ = [('attributes', wintypes.DWORD), ('creation', wintypes.FILETIME),
                        ('access', wintypes.FILETIME), ('write', wintypes.FILETIME),
                        ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD),
                        ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
                        ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]
        self._info_type = HandleInfo
        self._api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(HandleInfo)]
        self._api.GetFileInformationByHandle.restype = wintypes.BOOL
        try:
            for directory in reversed(self.path.parents):
                handle = self._open(directory, directory=True)
                self._handles.append(handle)
                self._verify_handle_path(handle, directory)
            if not self.path.is_relative_to(self.root):
                raise RuntimeError('Файл находится за пределами хранилища.')
            if self.directory and self.path == self.root:
                raise RuntimeError('Корневую папку хранилища удалять нельзя.')
            handle = self._open(self.path, directory=self.directory, selected=True)
            if self.directory:
                self._directory_handle = self._file_handle = handle
                self._verify()
                return self
            try:
                self._fd = msvcrt.open_osfhandle(handle, os.O_RDWR if self.created else os.O_RDONLY)
            except Exception:
                self._api.CloseHandle(handle)
                raise
            self._file_handle = handle  # Owned by _fd from this point onward.
            if self.created:
                self.expected = os.fstat(self._fd)
            self._verify()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _open(self, path, *, directory, selected=False):
        # READ_ATTRIBUTES; selected files additionally require DELETE access.
        access = 0x80 if directory else 0x80 | 0x10000 | 1
        if directory and selected:
            access |= 0x10000  # DELETE on the selected empty directory only.
        if self.created and not directory:
            access |= 2 | 0x100  # WRITE_DATA | WRITE_ATTRIBUTES on a new file.
        # FILE_SHARE_READ only: no concurrent writers, renames, or deletions.
        flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT / BACKUP_SEMANTICS
        disposition = 1 if self.created and not directory else 3  # CREATE_NEW / OPEN_EXISTING
        handle = self._api.CreateFileW(str(path), access, 1, None, disposition, flags, None)
        if handle == self._ctypes.c_void_p(-1).value:
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        try:
            info = self._info_type()
            if not self._api.GetFileInformationByHandle(handle, self._ctypes.byref(info)):
                raise self._ctypes.WinError(self._ctypes.get_last_error())
            if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
                raise RuntimeError('Ссылки, точки повторной обработки и неподходящие типы файлов запрещены.')
            return handle
        except BaseException:
            self._api.CloseHandle(handle)
            raise

    def _verify_handle_path(self, handle, expected):
        size = self._api.GetFinalPathNameByHandleW(handle, None, 0, 0)
        if not size:
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        buffer = self._ctypes.create_unicode_buffer(size + 1)
        length = self._api.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise RuntimeError('Не удалось проверить окончательный путь открытого файла.')
        actual = buffer.value
        if actual.startswith('\\\\?\\UNC\\'):
            actual = '\\\\' + actual[8:]
        elif actual.startswith('\\\\?\\'):
            actual = actual[4:]
        # UNC share roots have an optional final separator. The Windows handle
        # API omits it, while pathlib includes it in the root anchor.
        if PureWindowsPath(actual) != PureWindowsPath(expected):
            raise RuntimeError('Путь открытого файла изменился или вышел за пределы хранилища.')

    def _verify(self):
        if not self.path.is_relative_to(self.root):
            raise RuntimeError('Файл находится за пределами хранилища.')
        self._verify_handle_path(self._file_handle, self.path)
        if self.directory:
            return
        info = os.fstat(self._fd)
        if not stat.S_ISREG(info.st_mode) or _signature(info) != _signature(self.expected):
            raise RuntimeError('Открытый файл не совпадает с подтверждённым планом.')

    def delete(self):
        self._verify()
        # FILE_DISPOSITION_INFO.DeleteFile is a Windows BOOLEAN (one byte).
        disposition = self._ctypes.c_ubyte(1)
        if not self._api.SetFileInformationByHandle(self._file_handle, 4,
                                                   self._ctypes.byref(disposition), 1):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def copy_from(self, source):
        if not self.created:
            raise RuntimeError('Копировать можно только в новый файл.')
        with os.fdopen(os.dup(source._fd), 'rb') as incoming:
            with os.fdopen(os.dup(self._fd), 'wb') as outgoing:
                shutil.copyfileobj(incoming, outgoing)
                outgoing.flush()
                os.fsync(outgoing.fileno())
        # Set timestamps on the same owned handle, never through a pathname.
        ticks = source.expected.st_mtime_ns // 100 + 116444736000000000
        timestamp = self._ctypes.c_ulonglong(ticks)
        if not self._api.SetFileTime(self._file_handle, None, None, self._ctypes.byref(timestamp)):
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        self.expected = os.fstat(self._fd)
        if self.expected.st_size != source.expected.st_size:
            raise RuntimeError('Размер копии не совпадает с исходным файлом.')
        source._verify()
        self._verify()
        # Both file handles exclude external writers for the entire comparison
        # and source disposition, including across different volumes.
        def digest(fd):
            os.lseek(fd, 0, os.SEEK_SET)
            with os.fdopen(os.dup(fd), 'rb') as stream:
                return hashlib.file_digest(stream, 'sha256').digest()
        if digest(source._fd) != digest(self._fd):
            raise RuntimeError('Содержимое копии не совпадает с исходным файлом.')

    def discard_created(self):
        if not self.created:
            raise RuntimeError('Отказ от файла разрешён только для созданной копии.')
        self.expected = os.fstat(self._fd)
        self.delete()

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if self._fd is not None:
                try:
                    if exc_type is not None and self.created:
                        self.discard_created()
                finally:
                    os.close(self._fd)
                    self._fd = None
        finally:
            if self._directory_handle is not None:
                self._api.CloseHandle(self._directory_handle)
                self._directory_handle = None
            for handle in reversed(self._handles):
                self._api.CloseHandle(handle)
            self._handles.clear()


def _is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & 0x400)  # Windows reparse points.


def _signature(info):
    return (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)


def _safe_chain(path: Path):
    """Check lexical ancestors too: resolve() alone would conceal links."""
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if _is_link(info):
            raise RuntimeError('Символические ссылки и точки повторной обработки запрещены.')


class ManagedStorage:
    def __init__(self, roots: dict, log):
        if not isinstance(roots, dict) or set(roots) != {'quarantine', 'trash'}:
            raise RuntimeError('Нужно указать папки карантина и Trash.')
        self.roots = {}
        for storage, value in roots.items():
            path = Path(os.path.abspath(value))
            _safe_chain(path)
            canonical = path.resolve()
            if canonical == Path(canonical.anchor):
                raise RuntimeError('Корень диска нельзя использовать как хранилище.')
            if canonical.exists() and not canonical.is_dir():
                raise RuntimeError('Путь хранилища должен быть папкой.')
            self.roots[storage] = path
        self._canonical = {key: path.resolve() for key, path in self.roots.items()}
        q, t = self._canonical['quarantine'], self._canonical['trash']
        if q == t or q in t.parents or t in q.parents:
            raise RuntimeError('Папки карантина и Trash должны быть разными и не вложенными.')
        if not callable(log):
            raise RuntimeError('Нужен обработчик журнала действий.')
        self.log = log

    def _root(self, storage):
        if not isinstance(storage, str) or storage not in self.roots:
            raise RuntimeError('Неизвестное хранилище.')
        root = self.roots[storage]
        _safe_chain(root)
        if root.resolve() != self._canonical[storage]:
            raise RuntimeError('Путь хранилища изменился.')
        if root.exists() and not root.is_dir():
            raise RuntimeError('Путь хранилища должен быть папкой.')
        return root

    def _path(self, storage, relative):
        root = self._root(storage)
        if not isinstance(relative, str) or not relative or '\x00' in relative:
            raise RuntimeError('Нужно указать относительный путь файла.')
        windows = PureWindowsPath(relative)
        if windows.drive or windows.root or relative.startswith('/') or '\\' in relative:
            raise RuntimeError('Абсолютные пути и обратные разделители запрещены.')
        parts = relative.split('/')
        if any(part.startswith('.music-storage-') for part in parts):
            raise RuntimeError('Служебные файлы восстановления нельзя обрабатывать через интерфейс.')
        if any(part in ('', '.', '..') or ':' in part or part.endswith((' ', '.'))
               or re.search(r'[<>"|?*\x00-\x1f]', part) for part in parts):
            raise RuntimeError('Недопустимый относительный путь файла.')
        candidate = root.joinpath(*parts)
        _safe_chain(candidate)
        if not candidate.resolve().is_relative_to(self._canonical[storage]):
            raise RuntimeError('Файл находится за пределами хранилища.')
        return candidate

    def list(self, storage):
        root = self._root(storage)
        files, skipped = [], 0
        if root.exists():
            pending = [root]
            while pending:
                directory = pending.pop()
                try:
                    _safe_chain(directory)
                    with os.scandir(directory) as scanner:
                        entries = sorted(scanner, key=lambda entry: entry.name.casefold())
                except (OSError, RuntimeError) as error:
                    if directory == root:
                        raise RuntimeError('Не удалось прочитать папку хранилища.') from error
                    skipped += 1
                    continue
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if _is_link(info):
                            skipped += 1
                        elif stat.S_ISDIR(info.st_mode):
                            if not entry.name.startswith('.music-storage-'):
                                pending.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            path = Path(entry.path)
                            relative = path.relative_to(root)
                            # Apply the same path restrictions as the operation API.
                            text = relative.as_posix()
                            if '\\' in text or any(part in ('', '.', '..') or ':' in part or part.endswith((' ', '.'))
                                   or re.search(r'[<>"|?*\x00-\x1f]', part) for part in relative.parts):
                                raise RuntimeError('Недопустимый относительный путь файла.')
                            # Enumeration already supplied no-follow metadata; the
                            # mutation API independently revalidates the full path.
                            files.append({'file': text, 'path': str(path),
                                          'name': entry.name,
                                          'folder': '' if relative.parent == Path('.') else relative.parent.as_posix(),
                                          'format': path.suffix.removeprefix('.').upper(),
                                          'size': info.st_size, 'mtime_ns': info.st_mtime_ns})
                        else:
                            skipped += 1
                    except (OSError, RuntimeError):
                        skipped += 1
        files.sort(key=lambda row: row['file'].casefold())
        return {'ok': True, 'storage': storage, 'root': str(root), 'files': files, 'skipped': skipped}

    def _destination(self, relative, reserved=()):
        destination = self._path('trash', relative)
        index = 0
        # lexists catches dangling links instead of treating them as free names.
        while os.path.lexists(destination) or destination.relative_to(self.roots['trash']).as_posix().casefold() in reserved:
            index += 1
            base = Path(relative)
            name = f'{base.stem}__trash_{index}{base.suffix}'
            destination = self._path('trash', (base.parent / name).as_posix())
        return destination

    def _plan(self, body):
        if not isinstance(body, dict):
            raise RuntimeError('Неверный запрос операции с файлом.')
        storage, action, relative = body.get('storage'), body.get('action'), body.get('file')
        mode = body.get('mode', 'dry-run')
        if mode not in ('dry-run', 'real'):
            raise RuntimeError('Неизвестный режим обработки.')
        if not isinstance(action, str) or action not in ('trash', 'delete'):
            raise RuntimeError('Неизвестное действие с файлом.')
        if storage == 'trash' and action == 'trash':
            raise RuntimeError('Файл уже находится в Trash.')
        source = self._path(storage, relative)
        try:
            info = source.lstat()
        except OSError as error:
            raise RuntimeError('Файл хранилища недоступен.') from error
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            raise RuntimeError('Можно обрабатывать только обычный файл.')
        reserved = body.get('reserved_destinations', [])
        if not isinstance(reserved, list) or any(not isinstance(value, str) for value in reserved):
            raise RuntimeError('Неверный список занятых назначений.')
        # Reservations only exclude generated names; they never supply a path
        # to open, move, or delete. Case folding also covers SMB/Windows shares.
        destination = self._destination(relative, {value.casefold() for value in reserved}) if action == 'trash' else None
        token_data = {'roots': {key: str(value) for key, value in self._canonical.items()},
                      'source': str(source.resolve()), 'destination': str(destination or ''),
                      'signature': _signature(info), 'action': action, 'storage': storage}
        token = hashlib.sha256(json.dumps(token_data, ensure_ascii=True, sort_keys=True).encode()).hexdigest()
        return ({'ok': True, 'status': 'planned', 'storage': storage, 'file': relative,
                 'source': str(source), 'destination': str(destination or ''), 'size': info.st_size,
                 'destination_file': destination.relative_to(self.roots['trash']).as_posix() if destination else '',
                 'plan_token': token, 'action': action}, source, destination, info)

    def _audit(self, plan, status):
        self.log('storage_' + plan['action'], plan['source'], plan['destination'], status)
        print(f"Хранилище: {plan['action']} — {status}: {plan['file']}")

    def _verify_source(self, storage, relative, expected):
        source = self._path(storage, relative)
        current = source.lstat()
        if _is_link(current) or not stat.S_ISREG(current.st_mode) or _signature(current) != _signature(expected):
            raise RuntimeError('Файл изменился после предварительного просмотра.')
        return source

    def _make_parents(self, destination):
        root = self._root('trash')
        root.mkdir(parents=True, exist_ok=True)
        self._root('trash')
        current = root
        for part in destination.relative_to(root).parts[:-1]:
            current = current / part
            _safe_chain(current)
            current.mkdir(exist_ok=True)
            _safe_chain(current)

    def _delete_verified(self, storage, path, expected):
        root = self._root(storage)
        checked = self._path(storage, path.relative_to(root).as_posix())
        if WINDOWS_DELETION_SUPPORTED:
            with _WindowsFileLease(checked, root, expected) as lease:
                lease.delete()
        elif storage_posix is not None and storage_posix.SUPPORTED:
            storage_posix.delete_verified(checked, root, expected)
        else:
            raise RuntimeError('Безопасное удаление недоступно на этой платформе.')

    def _move(self, plan, source, destination, expected):
        if not WINDOWS_DELETION_SUPPORTED:
            if storage_posix is None or not storage_posix.SUPPORTED:
                raise RuntimeError('Безопасный перенос недоступен на этой платформе.')
            storage_posix.move_verified(source, self._root(plan['storage']),
                                        destination, self._root('trash'), expected)
            return
        self._make_parents(destination)
        self._path('trash', destination.relative_to(self.roots['trash']).as_posix())
        self._verify_source(plan['storage'], plan['file'], expected)
        with _WindowsFileLease(source, self._root(plan['storage']), expected) as incoming:
            with _WindowsFileLease(destination, self._root('trash'), create=True) as outgoing:
                outgoing.copy_from(incoming)
                # Keep the destination and its ancestors protected until the
                # exact source handle has accepted deletion.
                incoming.delete()

    def _prune_empty_parents(self, storage, source):
        try:
            root = self._root(storage)
        except (RuntimeError, OSError) as error:
            return [], str(error)
        current = source.parent
        removed = []
        while current != root and current.is_relative_to(root):
            try:
                checked = self._path(storage, current.relative_to(root).as_posix())
                if next(checked.iterdir(), None) is not None:
                    break
                self.log('storage_remove_empty_dir', str(checked), '', 'confirmed')
                if WINDOWS_DELETION_SUPPORTED:
                    with _WindowsFileLease(checked, root, directory=True) as lease:
                        lease.delete()  # Windows refuses to dispose nonempty directories.
                elif storage_posix is not None and storage_posix.SUPPORTED:
                    storage_posix.remove_empty_directory(checked, root)
                else:
                    raise RuntimeError('Безопасная очистка пустых папок недоступна.')
                removed.append(str(checked))
                self.log('storage_remove_empty_dir', str(checked), '', 'deleted')
                print(f'Удалена пустая папка: {checked}')
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST) or getattr(error, 'winerror', None) == 145:
                    break
                return removed, f'Не удалось убрать пустую папку {current}: {error}'
            except RuntimeError as error:
                return removed, str(error)
            current = current.parent
        return removed, ''

    def operation(self, body):
        try:
            plan, source, destination, info = self._plan(body)
            if body.get('mode', 'dry-run') == 'dry-run':
                self._audit(plan, 'planned')
                return plan
            confirmation = 'DELETE_STORAGE_FILE' if plan['action'] == 'delete' else 'MOVE_STORAGE_TO_TRASH'
            if body.get('confirm') != confirmation:
                raise RuntimeError('Требуется явное подтверждение действия.')
            if body.get('plan_token') != plan['plan_token']:
                raise RuntimeError('План устарел. Сначала повторите предварительный просмотр.')
            if not WINDOWS_DELETION_SUPPORTED and not (storage_posix is not None and storage_posix.SUPPORTED):
                raise RuntimeError('Безопасные реальные операции хранилища недоступны на этой платформе.')
            # Durable audit must succeed BEFORE touching the selected file.
            self._audit(plan, 'confirmed')
            try:
                self._verify_source(plan['storage'], plan['file'], info)
                if plan['action'] == 'delete':
                    self._delete_verified(plan['storage'], source, info)
                    status = 'deleted'
                else:
                    self._move(plan, source, destination, info)
                    status = 'moved'
            except Exception as error:
                recovery_path = getattr(error, 'recovery_path', None)
                try:
                    if recovery_path:
                        self.log('storage_recovery', plan['source'], str(recovery_path), 'preserved')
                        print(f'Хранилище: файл сохранён для восстановления: {recovery_path}')
                    self._audit(plan, 'failed')
                except Exception as log_error:
                    if recovery_path:
                        raise RuntimeError(f'Файл сохранён для восстановления: {recovery_path}. '
                                           'Запись результата в журнал не удалась.') from log_error
                    raise
                raise
            try:
                self._audit(plan, status)
            except Exception as error:
                raise RuntimeError('Действие выполнено, но запись результата в журнал не удалась.') from error
            removed, warning = self._prune_empty_parents(plan['storage'], source)
            if warning:
                print(warning)
            return dict(plan, status=status, removed_directories=removed, cleanup_warning=warning)
        except RuntimeError:
            raise
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError(f'Не удалось выполнить операцию хранилища: {error}') from error

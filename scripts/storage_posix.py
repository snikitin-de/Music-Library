"""Exact-file Linux transactions using anchored directories and private claims.

Linux has no unlink-by-file-handle primitive. Move the selected directory entry
into an unpredictable owner-only directory before verifying and unlinking it.
A racing replacement is restored without overwriting a newly occupied name.
Moves use one atomic, no-overwrite rename; cross-device moves fail safely.
"""
from __future__ import annotations

import ctypes
import errno
import os
import secrets
import stat
import sys
from contextlib import ExitStack
from pathlib import PurePosixPath


CLAIM_PREFIX = '.music-storage-'
_LIBC = ctypes.CDLL(None, use_errno=True) if sys.platform.startswith('linux') else None
_RENAME = getattr(_LIBC, 'renameat2', None) if _LIBC is not None else None
SUPPORTED = os.name == 'posix' and _RENAME is not None and hasattr(os, 'O_NOFOLLOW')
if _RENAME is not None:
    _RENAME.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    _RENAME.restype = ctypes.c_int


class _NativeFS:
    @staticmethod
    def _flags():
        return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def open_root(self, path, create=False):
        parts = PurePosixPath(path).parts[1:]
        descriptor = os.open('/', self._flags())
        try:
            for index, part in enumerate(parts):
                if create and index == len(parts) - 1:
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                child = os.open(part, self._flags(), dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def open_parent(self, root, parts, create=False):
        descriptor = os.dup(root)
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                child = os.open(part, self._flags(), dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def open_dir(self, descriptor, name):
        return os.open(name, self._flags(), dir_fd=descriptor)

    @staticmethod
    def mkdir(descriptor, name, mode):
        os.mkdir(name, mode=mode, dir_fd=descriptor)

    @staticmethod
    def info(descriptor):
        return os.fstat(descriptor)

    @staticmethod
    def stat(descriptor, name):
        return os.stat(name, dir_fd=descriptor, follow_symlinks=False)

    @staticmethod
    def rename(source_fd, source, destination_fd, destination):
        if _RENAME(source_fd, os.fsencode(source), destination_fd, os.fsencode(destination), 1):
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), source, None, destination)

    @staticmethod
    def unlink(descriptor, name):
        os.unlink(name, dir_fd=descriptor)

    @staticmethod
    def rmdir(descriptor, name):
        os.rmdir(name, dir_fd=descriptor)

    @staticmethod
    def close(descriptor):
        os.close(descriptor)


_FS = _NativeFS()


class StorageRecoveryError(RuntimeError):
    def __init__(self, recovery_path):
        self.recovery_path = str(recovery_path)
        super().__init__('Не удалось восстановить исходное имя без перезаписи. '
                         f'Файл сохранён для восстановления: {self.recovery_path}')


def _signature(info):
    return info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev


def _verify(info, expected):
    if not stat.S_ISREG(info.st_mode) or _signature(info) != _signature(expected):
        raise RuntimeError('Файл изменился после предварительного просмотра.')


def _paths(path, root):
    text, root_text = str(path), str(root)
    if '\\' in text or '\x00' in text or '\\' in root_text or '\x00' in root_text:
        raise RuntimeError('Недопустимый путь хранилища.')
    path, root = PurePosixPath(text), PurePosixPath(root_text)
    if not path.is_absolute() or not root.is_absolute() or root == PurePosixPath('/'):
        raise RuntimeError('Нужна отдельная абсолютная папка хранилища.')
    try:
        relative = path.relative_to(root)
    except ValueError as error:
        raise RuntimeError('Файл находится за пределами хранилища.') from error
    if not relative.parts or any(part in {'.', '..'} for part in (*path.parts, *root.parts)):
        raise RuntimeError('Недопустимый относительный путь файла.')
    return path, root, relative.parts


def _open_anchors(stack, path, root, create=False):
    path, root, parts = _paths(path, root)
    root_fd = _FS.open_root(root, create=create)
    stack.callback(_FS.close, root_fd)
    parent_fd = _FS.open_parent(root_fd, parts[:-1], create=create)
    stack.callback(_FS.close, parent_fd)
    return path, root, root_fd, parent_fd, parts[-1]


class _Claim:
    def __init__(self, path, root, root_fd, parent_fd, name, expected):
        self.path, self.root = path, root
        self.root_fd, self.parent_fd, self.name = root_fd, parent_fd, name
        self.expected = expected
        self.stage_name = None
        self.stage_fd = None
        self.claimed = False

    def __enter__(self):
        self.verify_entry(_FS.stat(self.parent_fd, self.name))
        try:
            for _ in range(8):
                name = CLAIM_PREFIX + secrets.token_hex(24)
                try:
                    _FS.mkdir(self.root_fd, name, 0o700)
                except FileExistsError:
                    continue
                self.stage_name = name
                break
            if self.stage_name is None:
                raise RuntimeError('Не удалось создать закрытую папку операции.')
            self.stage_fd = _FS.open_dir(self.root_fd, self.stage_name)
            info = _FS.info(self.stage_fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
                raise RuntimeError('Папка операции должна быть доступна только её владельцу.')
            _FS.rename(self.parent_fd, self.name, self.stage_fd, 'file')
            self.claimed = True
            self.verify()
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def verify(self):
        self.verify_entry(_FS.stat(self.stage_fd, 'file'))

    def verify_entry(self, info):
        _verify(info, self.expected)

    def delete(self):
        self.verify()
        _FS.unlink(self.stage_fd, 'file')
        self.claimed = False

    def move(self, destination_fd, name):
        self.verify()
        _FS.rename(self.stage_fd, 'file', destination_fd, name)
        self.claimed = False

    def __exit__(self, exc_type, exc_value, traceback):
        recovery = None
        try:
            if self.claimed:
                try:
                    _FS.rename(self.stage_fd, 'file', self.parent_fd, self.name)
                    self.claimed = False
                except OSError:
                    recovery = self.root / self.stage_name / 'file'
        finally:
            if self.stage_fd is not None:
                _FS.close(self.stage_fd)
                self.stage_fd = None
            if self.stage_name is not None and not self.claimed:
                # Never recursively remove anything, including unexpected entries.
                try:
                    _FS.rmdir(self.root_fd, self.stage_name)
                except OSError:
                    pass
        if recovery is not None:
            raise StorageRecoveryError(recovery) from exc_value
        return False


class _DirectoryClaim(_Claim):
    def verify_entry(self, info):
        if not stat.S_ISDIR(info.st_mode) or _signature(info) != _signature(self.expected):
            raise RuntimeError('Папка изменилась во время очистки.')

    def delete(self):
        self.verify()
        # A dirfd alone can follow an ancestor renamed outside the storage.
        # Commit only from the private claim under the held storage root;
        # restore the claimed directory if its original parent has escaped.
        root = PurePosixPath(os.readlink(f'/proc/self/fd/{self.root_fd}'))
        parent = PurePosixPath(os.readlink(f'/proc/self/fd/{self.parent_fd}'))
        stage = PurePosixPath(os.readlink(f'/proc/self/fd/{self.stage_fd}'))
        if root != self.root or not parent.is_relative_to(root) or stage.parent != root:
            raise RuntimeError('Папка перемещена за пределы хранилища. Очистка остановлена.')
        _FS.rmdir(self.stage_fd, 'file')
        self.claimed = False


def _require_supported():
    if not SUPPORTED:
        raise RuntimeError('Для безопасной операции Linux нужны dirfd, O_NOFOLLOW и renameat2.')


def delete_verified(path, root, expected):
    """Delete only the exact previewed entry after isolating its directory name."""
    _require_supported()
    with ExitStack() as stack:
        anchors = _open_anchors(stack, path, root)
        with _Claim(*anchors, expected) as claim:
            claim.delete()


def remove_empty_directory(path, root):
    """Remove one empty directory through no-follow parent descriptors."""
    _require_supported()
    with ExitStack() as stack:
        anchors = _open_anchors(stack, path, root)
        _, _, _, parent_fd, name = anchors
        info = _FS.stat(parent_fd, name)
        if not stat.S_ISDIR(info.st_mode):
            raise RuntimeError('Удалять можно только пустую обычную папку.')
        with _DirectoryClaim(*anchors, info) as claim:
            claim.delete()  # Never recursive; populated replacements are restored.


def move_verified(source, source_root, destination, destination_root, expected):
    """Atomically move one claimed file without replacing a destination entry."""
    _require_supported()
    source, source_root, _ = _paths(source, source_root)
    destination, destination_root, _ = _paths(destination, destination_root)
    if (source_root == destination_root or source_root in destination_root.parents
            or destination_root in source_root.parents):
        raise RuntimeError('Папки карантина и Trash должны быть отдельными.')
    with ExitStack() as stack:
        source_anchors = _open_anchors(stack, source, source_root)
        target_anchors = _open_anchors(stack, destination, destination_root, create=True)
        if _FS.info(source_anchors[3]).st_dev != _FS.info(target_anchors[3]).st_dev:
            raise RuntimeError('Безопасный перенос между файловыми системами недоступен. Файл оставлен на месте.')
        with _Claim(*source_anchors, expected) as claim:
            claim.move(target_anchors[3], target_anchors[4])

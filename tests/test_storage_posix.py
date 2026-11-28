"""Exercise the POSIX transaction against adversarial anchored filesystem operations."""
import errno
import importlib
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
try:
    storage = importlib.import_module('storage_posix')
except ModuleNotFoundError:
    storage = None


class Node:
    serial = 0
    def __init__(self, data=None, *, device=1, link=False):
        Node.serial += 1
        self.inode, self.device, self.data, self.link = Node.serial, device, data, link
        self.children = {} if data is None else None
    def info(self):
        return types.SimpleNamespace(st_ino=self.inode, st_dev=self.device,
            st_size=len(self.data or b''), st_mtime_ns=7,
            st_mode=(stat.S_IFLNK if self.link else stat.S_IFDIR if self.children is not None else stat.S_IFREG) | 0o700)


class Filesystem:
    """An inode/dirfd filesystem; renaming ancestors does not redirect open fds."""
    def __init__(self):
        self.tree=Node(); self.handles={}; self.counter=0; self.before_rename=None; self.before_unlink=None
        self.put('/managed/Q/Artist/track.flac', b'original')
        self.put('/managed/Q/neighbor.flac', b'neighbor')
        self.put('/managed/T/placeholder.txt', b'placeholder')
    def put(self, path, data, *, device=1, link=False):
        parts=PurePosixPath(path).parts[1:]; node=self.tree
        for part in parts[:-1]: node=node.children.setdefault(part,Node(device=device))
        node.children[parts[-1]]=Node(data,device=device,link=link)
        return node.children[parts[-1]]
    def get(self, path):
        node=self.tree
        for part in PurePosixPath(path).parts[1:]: node=node.children[part]
        return node
    def handle(self,node):
        self.counter+=1;self.handles[self.counter]=node;return self.counter
    def open_root(self,path,create=False):
        node=self.tree;parts=PurePosixPath(path).parts[1:]
        for i,part in enumerate(parts):
            if part not in node.children:
                if not create or i!=len(parts)-1:raise FileNotFoundError(path)
                node.children[part]=Node(device=node.device)
            node=node.children[part]
            if node.link or node.children is None:raise OSError(errno.ELOOP,'linked directory')
        return self.handle(node)
    def open_parent(self,root,parts,create=False):
        node=self.handles[root]
        for part in parts:
            if part not in node.children:
                if not create:raise FileNotFoundError(part)
                node.children[part]=Node(device=node.device)
            node=node.children[part]
            if node.link or node.children is None:raise OSError(errno.ELOOP,'linked directory')
        return self.handle(node)
    def mkdir(self,fd,name,mode):
        node=self.handles[fd]
        if name in node.children:raise FileExistsError(name)
        node.children[name]=Node(device=node.device)
    def open_dir(self,fd,name):return self.open_parent(fd,[name])
    def info(self,fd):return self.handles[fd].info()
    def stat(self,fd,name):
        try:return self.handles[fd].children[name].info()
        except KeyError:raise FileNotFoundError(name)
    def rename(self,source_fd,source,destination_fd,destination):
        if self.before_rename:self.before_rename(source_fd,source,destination_fd,destination)
        src=self.handles[source_fd];dst=self.handles[destination_fd]
        if destination in dst.children:raise FileExistsError(destination)
        if src.device!=dst.device:raise OSError(errno.EXDEV,'cross device')
        dst.children[destination]=src.children.pop(source)
    def unlink(self,fd,name):
        if self.before_unlink:self.before_unlink(fd,name)
        node=self.handles[fd].children[name]
        if node.children is not None:raise IsADirectoryError(name)
        del self.handles[fd].children[name]
    def rmdir(self,fd,name):
        node=self.handles[fd].children[name]
        if node.children:raise OSError(errno.ENOTEMPTY,'not empty')
        del self.handles[fd].children[name]
    def close(self,fd):del self.handles[fd]


class PosixProtocolTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(storage,'The POSIX storage transaction must be implemented')
        self.fs=Filesystem();self.root=PurePosixPath('/managed/Q');self.source=self.root/'Artist/track.flac'
        self.expected=self.fs.get(self.source).info()
        self.patches=[patch.object(storage,'_FS',self.fs),patch.object(storage,'SUPPORTED',True)]
        for item in self.patches:item.start();self.addCleanup(item.stop)
    def test_delete_removes_exact_file_preserving_neighbors_and_directories(self):
        storage.delete_verified(self.source,self.root,self.expected)
        self.assertNotIn('track.flac',self.fs.get('/managed/Q/Artist').children)
        self.assertEqual(self.fs.get('/managed/Q/neighbor.flac').data,b'neighbor')
        self.assertEqual(set(self.fs.get(self.root).children),{'Artist','neighbor.flac'})
        self.assertEqual(self.fs.handles,{})
    def test_move_preserves_bytes_and_relative_destination_without_overwrite(self):
        storage.move_verified(self.source,self.root,PurePosixPath('/managed/T/Artist/track.flac'),PurePosixPath('/managed/T'),self.expected)
        self.assertEqual(self.fs.get('/managed/T/Artist/track.flac').data,b'original')
        self.assertNotIn('track.flac',self.fs.get('/managed/Q/Artist').children)
        self.assertEqual(self.fs.get('/managed/T/placeholder.txt').data,b'placeholder')
        self.assertEqual(self.fs.handles,{})
    def test_replacement_before_claim_is_restored_and_never_deleted(self):
        original=self.fs.get(self.source);calls=[]
        def race(*args):
            calls.append(args)
            if len(calls)==1:self.fs.put(self.source,b'replacement')
        self.fs.before_rename=race
        with self.assertRaises(RuntimeError):storage.delete_verified(self.source,self.root,self.expected)
        self.assertEqual(self.fs.get(self.source).data,b'replacement')
        self.assertEqual(original.data,b'original');self.assertEqual(self.fs.handles,{})
    def test_destination_race_restores_source_and_keeps_colliding_file(self):
        destination=PurePosixPath('/managed/T/Artist/track.flac')
        def race(source_fd,source,destination_fd,name):
            if name=='track.flac' and self.fs.handles[destination_fd] is self.fs.get('/managed/T/Artist'):
                self.fs.put(destination,b'concurrent destination')
        self.fs.before_rename=race
        with self.assertRaises((OSError,RuntimeError)):
            storage.move_verified(self.source,self.root,destination,PurePosixPath('/managed/T'),self.expected)
        self.assertEqual(self.fs.get(self.source).data,b'original')
        self.assertEqual(self.fs.get(destination).data,b'concurrent destination')
        self.assertEqual(self.fs.handles,{})
    def test_failed_restore_preserves_claim_and_reports_recovery_path(self):
        calls=[]
        def race(source_fd,source,destination_fd,destination):
            calls.append(destination)
            if len(calls)==1:self.fs.put(self.source,b'replacement')
            elif len(calls)==2:self.fs.put(self.source,b'new occupant')
        self.fs.before_rename=race
        with self.assertRaisesRegex(RuntimeError,'восстанов|сохран|recovery') as caught:
            storage.delete_verified(self.source,self.root,self.expected)
        self.assertEqual(self.fs.get(self.source).data,b'new occupant')
        claims=[n for name,n in self.fs.get(self.root).children.items() if name.startswith('.music-storage-')]
        self.assertEqual(len(claims),1);self.assertEqual(claims[0].children['file'].data,b'replacement')
        self.assertIn('/managed/Q/.music-storage-',str(caught.exception))
        self.assertTrue(str(caught.exception.recovery_path).startswith('/managed/Q/.music-storage-'))
        self.assertEqual(self.fs.handles,{})
    def test_ancestor_replacement_cannot_redirect_final_delete(self):
        outside=self.fs.put('/outside/track.flac',b'outside')
        def race(fd,name):
            self.fs.get('/managed/Q').children['Artist']=self.fs.get('/outside')
        self.fs.before_unlink=race
        storage.delete_verified(self.source,self.root,self.expected)
        self.assertEqual(outside.data,b'outside');self.assertEqual(self.fs.get('/outside/track.flac').data,b'outside')
        self.assertEqual(self.fs.handles,{})
    def test_symlinked_parent_and_outside_paths_are_rejected(self):
        self.fs.get('/managed/Q/Artist').link=True
        with self.assertRaises((OSError,RuntimeError)):storage.delete_verified(self.source,self.root,self.expected)
        with self.assertRaises(RuntimeError):storage.delete_verified(PurePosixPath('/outside/file'),self.root,self.expected)
        self.assertEqual(self.fs.get(self.source).data,b'original');self.assertEqual(self.fs.handles,{})
    def test_cross_device_move_leaves_source_intact(self):
        self.fs.get('/managed/T').device=2
        with self.assertRaises((OSError,RuntimeError)):
            storage.move_verified(self.source,self.root,PurePosixPath('/managed/T/track.flac'),PurePosixPath('/managed/T'),self.expected)
        self.assertEqual(self.fs.get(self.source).data,b'original')
        self.assertNotIn('track.flac',self.fs.get('/managed/T').children)
        self.assertEqual(self.fs.handles,{})


@unittest.skipUnless(storage is not None and getattr(storage,'SUPPORTED',False),'Native Linux dirfd transaction')
class PosixNativeTests(unittest.TestCase):
    def test_empty_cleanup_does_not_remove_directory_from_parent_moved_outside_storage(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);q=base/'Q';target=q/'Artist'/'Album';target.mkdir(parents=True)
            outside=base/'outside';original=storage._FS.open_parent
            def race(fd,parts,create=False):
                result=original(fd,parts,create=create)
                if parts==('Artist',):(q/'Artist').rename(outside)
                return result
            with patch.object(storage._FS,'open_parent',race):
                with self.assertRaises(RuntimeError):storage.remove_empty_directory(target,q)
            self.assertTrue((outside/'Album').is_dir());self.assertTrue(q.is_dir())

    def test_real_delete_and_move_use_linux_noreplace_operations(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);q=root/'Quarantine';q.mkdir();t=root/'Trash'
            source=q/'track.flac';source.write_bytes(b'audio')
            storage.move_verified(source,q,t/'Artist/track.flac',t,source.stat())
            destination=t/'Artist/track.flac'
            self.assertFalse(source.exists());self.assertEqual(destination.read_bytes(),b'audio')
            storage.delete_verified(destination,t,destination.stat())
            self.assertFalse(destination.exists());self.assertTrue(destination.parent.is_dir())
    def test_native_symlink_parent_never_reaches_outside_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);q=root/'Quarantine';q.mkdir();outside=root/'outside';outside.mkdir()
            source=outside/'track.flac';source.write_bytes(b'outside');(q/'linked').symlink_to(outside,target_is_directory=True)
            with self.assertRaises((OSError,RuntimeError)):storage.delete_verified(q/'linked/track.flac',q,source.stat())
            self.assertEqual(source.read_bytes(),b'outside')

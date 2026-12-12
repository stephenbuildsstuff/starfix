# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Map tiles for the screen: drawn by worker processes (render.py), kept in memory as screen-ready surfaces,
and shown blurry from a parent tile until the sharp one arrives."""

import glob
import hashlib
import multiprocessing as mp
import os
import queue
import shutil
from collections import OrderedDict

import pygame

import render
import tiles as T


def find_maps(dirs):
    out = []
    for d in dirs:
        out.extend(sorted(glob.glob(os.path.join(d, "*.pmtiles"))))
    seen, uniq = set(), []
    for p in out:
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            uniq.append(p)
    return uniq


class TileManager:
    def __init__(self, map_paths, cache_root, log, workers=None, mem_tiles=180):
        self.log = log
        self.paths = map_paths
        self.archives = []
        for p in map_paths:
            try:
                self.archives.append(T.Archive(p))
            except (OSError, ValueError, KeyError) as exc:
                log("maps: cannot read %s (%s)" % (os.path.basename(p), exc.__class__.__name__))
        key = hashlib.sha1("|".join(sorted(a.key for a in self.archives)).encode()).hexdigest()[:12]
        self.cache_dir = os.path.join(cache_root, "tiles", "%s-%s" % (T.STYLE_VERSION, key))
        self._tidy(os.path.join(cache_root, "tiles"), os.path.basename(self.cache_dir))
        os.makedirs(self.cache_dir, exist_ok=True)
        n = workers or max(1, min(3, (os.cpu_count() or 2) - 1))
        ctx = mp.get_context("spawn")
        self.pool = ctx.Pool(processes=n, initializer=render.worker_init, initargs=(map_paths, self.cache_dir)) \
            if self.archives else None
        self.nworkers = n
        self.mem = OrderedDict()          # (z,x,y) -> (surface, labels)
        self.cap = mem_tiles
        self.empty = set()                # tiles no archive has
        self.inflight = set()
        self.done = queue.Queue()
        self.fmt = None                   # a surface in the screen's format, for convert()
        self.scaled = OrderedDict()       # fallback pieces cut from parents
        self.errors = 0

    def _tidy(self, root, keep):
        """Old cache folders (another style or other maps) are removed: only folders inside our own cache."""
        try:
            for d in os.listdir(root):
                full = os.path.join(root, d)
                if d != keep and os.path.isdir(full) and not os.path.islink(full):
                    shutil.rmtree(full, ignore_errors=True)
        except OSError:
            pass

    def coverage(self):
        """The union of the archives' bounds and their zoom range (for 'go to my map')."""
        if not self.archives:
            return None
        a = max(self.archives, key=lambda a: (a.maxz, -abs(a.bounds[2] - a.bounds[0])))
        return a.bounds, a.minz, a.maxz

    def max_zoom(self):
        return max([a.maxz for a in self.archives] or [0])

    def get(self, key):
        v = self.mem.get(key)
        if v is not None:
            self.mem.move_to_end(key)
        return v

    def missing(self, key):
        return key in self.empty

    def request(self, keys):
        """keys in order of importance; starts as many as the workers can take now."""
        if self.pool is None:
            return
        limit = self.nworkers * 2
        for key in keys:
            if len(self.inflight) >= limit:
                break
            if key in self.mem or key in self.inflight or key in self.empty:
                continue
            self.inflight.add(key)
            self.pool.apply_async(render.worker_render, (key,), callback=self.done.put,
                                  error_callback=lambda exc, k=key: self.done.put((k, None, [], repr(exc))))

    def poll(self):
        """Take finished tiles in; True when anything arrived."""
        got = False
        while True:
            try:
                key, rgb, labels, err = self.done.get_nowait()
            except queue.Empty:
                return got
            key = tuple(key)
            self.inflight.discard(key)
            got = True
            if err:
                self.errors += 1
                if self.errors <= 5:
                    self.log("maps: tile %s failed (%s)" % ("/".join(map(str, key)), err[:120]))
                self.empty.add(key)
                continue
            if rgb is None:
                self.empty.add(key)
                continue
            surf = pygame.image.frombuffer(rgb, (T.TILE, T.TILE), "RGB")
            surf = surf.convert(self.fmt) if self.fmt is not None else surf.copy()
            self.mem[key] = (surf, labels)
            while len(self.mem) > self.cap:
                self.mem.popitem(last=False)

    def fallback(self, key):
        """A blurry stand-in cut from the nearest parent in memory (up to 4 levels up), or None."""
        z, x, y = key
        for up in range(1, 5):
            if z - up < 0:
                break
            pk = (z - up, x >> up, y >> up)
            p = self.mem.get(pk)
            if p is None:
                continue
            sk = (key, up)
            s = self.scaled.get(sk)
            if s is None:
                n = 1 << up
                size = T.TILE // n
                if size < 1:
                    return None
                sx, sy = (x % n) * size, (y % n) * size
                s = pygame.transform.scale(p[0].subsurface((sx, sy, size, size)), (T.TILE, T.TILE))
                self.scaled[sk] = s
                while len(self.scaled) > 64:
                    self.scaled.popitem(last=False)
            return s
        return None

    def busy(self):
        return bool(self.inflight)

    def close(self):
        if self.pool is not None:
            self.pool.terminate()
            self.pool = None

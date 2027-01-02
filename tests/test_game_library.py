import io
import hashlib
from importlib.util import find_spec
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import threading
import unittest
from unittest import mock

from launcher.game_library import Library, Compatibility, safe_name, hash_image
from launcher.achievements import engine_path


def _png_chunk_types(data):
    chunks = []
    pos = 8  # PNG signature
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        chunks.append(data[pos + 4:pos + 8])
        pos += 12 + length
    return chunks


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.library = Library(self.root / "catalog")

    def tearDown(self):
        self.temporary.cleanup()

    def test_general_and_achievement_catalogues_coexist(self):
        from launcher import library_catalog
        common = self.root / "shared-library"
        common.mkdir()
        with library_catalog.Catalog(common / "catalog.sqlite3") as general:
            achievements = Library(common)
            achievements.save_game({"title": "Achievement catalogue title"})
            self.assertEqual(general.list_games(), [])
            self.assertEqual(achievements.games()[0]["title"], "Achievement catalogue title")
            self.assertNotEqual(general.path, achievements.database)
        with library_catalog.Catalog(common / "catalog.sqlite3") as general:
            self.assertEqual(general.list_games(), [])

    def test_opt_in_shared_index_adds_nested_metadata_without_merging_ra_ids(self):
        from launcher.library_catalog import Catalog
        from tests.test_disc_identity import iso_fixture
        folder = self.root / "games"
        (folder / "DVD").mkdir(parents=True)
        (folder / "POPS").mkdir()
        (folder / "DVD" / "Live.iso").write_bytes(iso_fixture())
        (folder / "POPS" / "PS1.vcd").write_bytes(b"Existing PS1 image")
        nested = folder / "RPG" / "Nested.iso"
        nested.parent.mkdir()
        nested.write_bytes(iso_fixture())
        with Catalog(self.library.directory / "catalog.sqlite3") as general:
            row_id = general.upsert(nested, "UNKNOWN")
            general.edit(row_id, "My custom PS2 title", "", "Notes stay in the general DB")
            general.inspect_identities(folder)
            self.library.save_game({"title": "Independent RA catalogue"})
            before_general = general.path.read_bytes()
            before_ra = self.library.database.read_bytes()
            legacy = Library.installed(folder)
            self.assertEqual({row["name"] for row in legacy}, {"Live.iso", "PS1.vcd"})
            snapshot = self.library.shared_index(folder)
            images = Library.installed(folder, index=snapshot)
            self.assertEqual(len(images), 3)
            shared = next(row for row in images if "source_id" in row)
            self.assertEqual(shared["relative_path"], "RPG/Nested.iso")
            self.assertEqual(shared["catalog_title"], "My custom PS2 title")
            self.assertEqual((shared["kind"], shared["boot_serial"]), ("UNKNOWN", "SLUS_123.45"))
            self.assertNotIn("id", shared)
            self.assertNotIn("game_id", shared)
            self.assertEqual(general.path.read_bytes(), before_general)
            self.assertEqual(self.library.database.read_bytes(), before_ra)
            self.assertEqual(self.library.games()[0]["title"], "Independent RA catalogue")

    def test_shared_index_overlays_a_flat_image_once_and_preserves_default_api(self):
        from launcher.library_catalog import Catalog
        from tests.test_disc_identity import iso_fixture
        folder = self.root / "games"
        (folder / "DVD").mkdir(parents=True)
        image = folder / "DVD" / "Flat.iso"
        image.write_bytes(iso_fixture())
        with Catalog(self.library.directory / "catalog.sqlite3") as general:
            general.upsert(image)
            snapshot = self.library.shared_index(folder)
            self.assertEqual(len(Library.installed(folder, index=snapshot)), 1)
            self.assertNotIn("source_id", Library.installed(folder)[0])
            other = self.root / "other"
            other.mkdir()
            with self.assertRaisesRegex(ValueError, "different games root"):
                Library.installed(other, index=snapshot)
            cancel = threading.Event()
            cancel.set()
            self.assertEqual(Library.installed(folder, index=snapshot, cancel=cancel), [])

    def test_shared_index_missing_catalogue_does_not_create_or_migrate_it(self):
        folder = self.root / "games"
        folder.mkdir()
        with self.assertRaisesRegex(ValueError, "Desktop LIBRARY"):
            self.library.shared_index(folder)
        self.assertFalse((self.library.directory / "catalog.sqlite3").exists())

    def test_shared_index_selected_root_alias_keeps_ordinary_ps1_images(self):
        from launcher.library_catalog import Catalog
        folder = self.root / "games"
        (folder / "POPS").mkdir(parents=True)
        (folder / "POPS" / "PS1.vcd").write_bytes(b"POPS image")
        alias = self.root / "alias"
        try:
            alias.symlink_to(folder, target_is_directory=True)
        except OSError:
            self.skipTest("Host cannot create directory symlinks")
        with Catalog(self.library.directory / "catalog.sqlite3"):
            index = self.library.shared_index(alias)
            rows = Library.installed(alias, index=index)
        self.assertEqual([(row["kind"], row["name"]) for row in rows], [("POPS", "PS1.vcd")])

    def test_shared_discovery_rejects_linked_media_directory_before_listing_it(self):
        from launcher.library_catalog import Catalog
        folder = self.root / "games"
        folder.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "Outside.iso").write_bytes(b"outside library root")
        linked = folder.resolve() / "DVD"
        try:
            linked.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Host cannot create directory symlinks")
        with Catalog(self.library.directory / "catalog.sqlite3"):
            index = self.library.shared_index(folder)
        iterdir = Path.iterdir

        def contained(path):
            if path == linked:
                raise AssertionError("Shared discovery traversed a linked directory")
            return iterdir(path)

        with mock.patch.object(Path, "iterdir", contained):
            self.assertEqual(Library.installed(folder, index=index), [])

    def test_caduceus_import_preserves_existing_and_backups_committed_data(self):
        self.library.save_game({"title": "Existing", "downloadUrl": "https://example.com/game.iso"})
        source = self.root / "catalog.json"
        source.write_text(json.dumps({"games": [{"title": "existing", "icon": "https://example.com/new.png"},
                                                {"title": "New", "_id": {"$oid": "unique"}, "gameId": "SLUS_123.45"}]}))
        added, skipped, backup = self.library.import_catalog(source)
        self.assertEqual((added, skipped), (1, 1))
        self.assertEqual(self.library.games("Existing")[0]["icon"], "")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT title FROM games").fetchall(), [("Existing",)])
        self.assertEqual(self.library.games("New")[0]["game_id"], "SLUS_123.45")

    @unittest.skipUnless(find_spec("PIL"), "Pillow required for image export test")
    def test_cover_export_is_indexed_and_preserves_existing_opl_art(self):
        from PIL import Image

        image = Image.new("RGBA", (32, 32), (40, 110, 220, 128))
        source = io.BytesIO()
        image.save(source, "PNG")
        source_bytes = source.getvalue()
        game_root = self.root / "games"
        game_root.mkdir()
        artwork = game_root / "ART"
        artwork.mkdir()
        console_cover = artwork / "SLUS_123.45_COV.png"
        console_cover.write_bytes(b"custom user artwork")
        record = {"id": 7, "game_id": "SLUS_123.45",
                  "icon": "https://example.com/cover.png"}
        with mock.patch("launcher.game_library.urllib.request.urlopen",
                        side_effect=lambda *args, **kwargs: io.BytesIO(source_bytes)):
            cached = self.library.repair_cover(record, game_root)
            self.assertEqual(console_cover.read_bytes(), b"custom user artwork")
            console_cover.unlink()
            self.library.repair_cover(record, game_root)
        for path in (Path(cached), console_cover):
            self.assertIn(b"tRNS", _png_chunk_types(path.read_bytes()))
            with Image.open(path) as output:
                self.assertEqual(output.mode, "P")
                self.assertEqual(output.getpixel((0, 0)), 0)
                self.assertTrue(
                    "transparency" in output.info
                    or getattr(output.palette, "mode", None) == "RGBA"
                )
                self.assertEqual(output.convert("RGBA").getpixel((0, 0))[3], 128)

    def test_invalid_import_is_atomic(self):
        source = self.root / "catalog.json"
        source.write_text(json.dumps([{"title": "Good"}, {"title": "Bad", "downloadUrl": "file:///secret"}]))
        with self.assertRaises(ValueError):
            self.library.import_catalog(source)
        self.assertEqual(self.library.games(), [])

    def test_backup_rejects_live_database_and_hardlink(self):
        with self.assertRaises(ValueError):
            self.library.backup(self.library.database)
        linked = self.root / "linked.sqlite3"
        try:
            os.link(self.library.database, linked)
        except OSError:
            return
        with self.assertRaises(ValueError):
            self.library.backup(linked)

    def test_completed_transfer_is_visible_and_never_overwrites(self):
        folder = self.root / "games"
        installed = Library.transfer(io.BytesIO(b"image data"), folder, "DVD", "Example.iso", 10)
        self.assertEqual(Path(installed).read_bytes(), b"image data")
        with self.assertRaises(FileExistsError):
            Library.transfer(io.BytesIO(b"replacement"), folder, "DVD", "Example.iso")
        self.assertEqual(Path(installed).read_bytes(), b"image data")
        self.assertEqual(len(Library.installed(folder)), 1)

    def test_cancel_and_short_download_leave_no_served_image_or_partial(self):
        folder = self.root / "games"
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            Library.transfer(io.BytesIO(b"partial"), folder, "DVD", "Cancelled.iso", cancel=cancel)
        with self.assertRaises(ValueError):
            Library.transfer(io.BytesIO(b"partial"), folder, "DVD", "Short.iso", total=100)
        self.assertEqual(list((folder / "DVD").iterdir()), [])

    def test_cross_platform_unsafe_names_are_rejected(self):
        for name in ("../game.iso", "game:stream.iso", "CON.iso", "bad?.iso", "trailing.iso "):
            with self.assertRaises(ValueError):
                safe_name(name)

    def test_api_failure_never_caches_unmatched(self):
        image = self.root / "Example.iso"
        image.write_bytes(b"ISO fixture")
        account = mock.Mock()
        account.request.side_effect = OSError("offline")
        scanner = Compatibility(self.library, account)
        with self.assertRaises(OSError):
            scanner.check(image)
        with self.library.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM image_status").fetchone()[0], 0)

    def test_offline_refresh_preserves_only_unchanged_cached_iso(self):
        image = self.root / "Example.iso"
        image.write_bytes(b"ISO fixture")
        account = mock.Mock()
        account.request.return_value = [{"ID": 12, "Title": "Game", "NumAchievements": 5, "Hashes": ["a" * 32]}]
        scanner = Compatibility(self.library, account)
        with mock.patch("launcher.game_library.hash_image", return_value="a" * 32):
            expected = scanner.check(image)
        account.request.side_effect = OSError("offline")
        scanner.index["at"] = 0
        self.assertEqual(scanner.check(image), expected)
        image.write_bytes(b"Changed ISO fixture")
        with self.assertRaises(OSError):
            scanner.check(image)
        vcd = self.root / "Example.vcd"
        vcd.write_bytes(b"VCD fixture")
        with self.assertRaises(OSError):
            scanner.check(vcd)

    def test_hash_cache_invalidates_when_image_changes(self):
        image = self.root / "Example.iso"
        image.write_bytes(b"ISO fixture")
        account = mock.Mock()
        account.request.return_value = [{"ID": 12, "Title": "Game", "NumAchievements": 5, "Hashes": ["a" * 32]}]
        scanner = Compatibility(self.library, account)
        with mock.patch("launcher.game_library.hash_image", return_value="a" * 32) as hashing:
            self.assertEqual(scanner.check(image)["status"], "compatible")
            self.assertEqual(scanner.check(image)["count"], 5)
            self.assertEqual(hashing.call_count, 1)
            image.write_bytes(b"Different image size")
            scanner.check(image)
            self.assertEqual(hashing.call_count, 2)
        self.assertEqual([call.kwargs["i"] for call in account.request.call_args_list], [21, 12])

    @unittest.skipUnless(engine_path().is_file(), "native achievement engine required")
    def test_native_ps2_hash_matches_independent_boot_name_and_elf_digest(self):
        # Minimal ISO9660 with known SYSTEM.CNF and a unique synthetic ELF.
        image = bytearray(24 * 2048)

        def record(name, sector, size, flags=0):
            length = 33 + len(name)
            length += length % 2
            result = bytearray(length)
            result[0] = length
            result[2:6] = sector.to_bytes(4, "little")
            result[6:10] = sector.to_bytes(4, "big")
            result[10:14] = size.to_bytes(4, "little")
            result[14:18] = size.to_bytes(4, "big")
            result[25] = flags
            result[28:32] = b"\1\0\0\1"
            result[32] = len(name)
            result[33:33 + len(name)] = name
            return result

        boot_name = b"SLUS_123.45"
        elf = b"\x7fELF" + bytes(range(256)) * 3
        cnf = b"BOOT2 = cdrom0:\\" + boot_name + b";1\r\nVER = 1.00\r\n"
        pvd = 16 * 2048
        image[pvd:pvd + 7] = b"\1CD001\1"
        image[pvd + 128:pvd + 132] = b"\0\10\10\0"
        root = record(b"\0", 20, 2048, 2)
        image[pvd + 156:pvd + 156 + len(root)] = root
        directory = root + record(b"\1", 20, 2048, 2) + record(b"SYSTEM.CNF;1", 21, len(cnf)) + record(boot_name + b";1", 22, len(elf))
        image[20 * 2048:20 * 2048 + len(directory)] = directory
        image[21 * 2048:21 * 2048 + len(cnf)] = cnf
        image[22 * 2048:22 * 2048 + len(elf)] = elf
        path = self.root / "Image with spaces.iso"
        path.write_bytes(image)
        self.assertEqual(hash_image(path), hashlib.md5(boot_name + elf).hexdigest())

"""Policy for opt-in audio, video and file attachments."""

import hashlib
import unittest

from bridge import attachments


class AttachmentPolicy(unittest.TestCase):
    def test_existing_bindings_stay_closed_until_the_owner_opts_in(self):
        self.assertFalse(attachments.enabled({"sync_images": True}))
        self.assertFalse(attachments.enabled({"sync_attachments": "yes"}))
        self.assertTrue(attachments.enabled({"sync_attachments": True}))

    def test_only_allowlisted_types_and_bounded_sizes_are_admitted(self):
        self.assertTrue(attachments.admitted("audio/mpeg", 1))
        self.assertFalse(attachments.admitted("application/x-msdownload", 1))
        self.assertFalse(attachments.admitted("audio/mpeg", 0))
        self.assertFalse(attachments.admitted("audio/mpeg", attachments.MAX_BYTES + 1))

    def test_file_names_are_plain_and_take_the_admitted_extension(self):
        self.assertEqual(attachments.safe_name("../../etc/report.exe", "application/pdf"), "report.pdf")
        self.assertEqual(attachments.safe_name("..\\..\\x.sh", "audio/mpeg"), "x.mp3")
        self.assertEqual(attachments.safe_name("bad<name>\x00.mp4", "video/mp4"), "bad_name__.mp4")
        self.assertEqual(attachments.safe_name("...", "video/mp4"), "attachment.mp4")

    def test_downloads_must_match_the_admitted_size_and_digest(self):
        data = b"clip"
        ref = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        self.assertTrue(attachments.verified(data, ref))
        self.assertFalse(attachments.verified(data + b"!", ref))
        self.assertFalse(attachments.verified(b"CLIP", ref))
        self.assertFalse(attachments.verified(data, {"size": len(data)}))

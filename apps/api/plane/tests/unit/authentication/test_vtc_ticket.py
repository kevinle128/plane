# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import base64
import pytest

from plane.authentication.provider.vtc.ticket import (
    TicketError,
    decode_ticket,
    derive_key,
    triple_des_decrypt,
)
from plane.tests.vtc_ticket_helpers import (
    FAKE_PRIVATE_KEY as PRIVATE_KEY,
    FAKE_PUBLIC_KEY as PUBLIC_KEY,
    encode_ticket,
    triple_des_encrypt,
)

SAMPLE = {
    "email": "a.b@vtc.vn",
    "user_id": "10482",
    "login_time_text": "2026-11-20 09:15:00",
    "request_ip": "10.0.0.1",
}
# Produced by a .NET copy of the VTC reference code with the fake keys above; it holds a "+".
NET_UD = (
    "LKxYvx7vvqXiKcVPec2xLOGMQsJwvTS1zgkRIKSrY0OYAGCH3txbRP2rwZylXlCBvOOYzQXFtaaOVmLX3jYn1p7/"
    "unN347pVi0eY4VXqxkRtaXicDlFgzwa11beqhF+R"
)


def outer(text):
    inner = triple_des_encrypt(PUBLIC_KEY + PRIVATE_KEY, text)
    return triple_des_encrypt(PRIVATE_KEY, f"{inner}|{PUBLIC_KEY}")


def reason_of(ud):
    with pytest.raises(TicketError) as info:
        decode_ticket(ud, PRIVATE_KEY)
    return info.value.reason


@pytest.mark.unit
class TestDeriveKey:
    def test_uses_lowercase_hex_md5(self):
        # MD5("abc") = 900150983cd24fb0d6963f7d28e17f72
        assert derive_key("abc") == b"900150983cd24fb0d6963f7d"

    def test_non_ascii_key_text_becomes_question_marks(self):
        assert derive_key("tést") == derive_key("t?st")
        assert derive_key("a\U0001f600b") == derive_key("a??b")


@pytest.mark.unit
class TestTripleDesCipher:
    def test_round_trips_ascii_text(self):
        assert triple_des_decrypt(PRIVATE_KEY, triple_des_encrypt(PRIVATE_KEY, "a|b|c")) == "a|b|c"

    def test_trims_before_encrypting(self):
        assert triple_des_decrypt(PRIVATE_KEY, triple_des_encrypt(PRIVATE_KEY, "  x  ")) == "x"

    def test_matches_a_fixed_vector(self):
        vector = "SA7lFiPacJ7G7lNUcF9GFg=="
        assert triple_des_encrypt(PRIVATE_KEY, "hello|world") == vector
        assert triple_des_decrypt(PRIVATE_KEY, vector) == "hello|world"

    def test_matches_vectors_with_non_ascii_text(self):
        assert triple_des_encrypt("tést-kéy", "  hé|llo  ") == "bvUW888WfZo="
        assert triple_des_decrypt("tést-kéy", "bvUW888WfZo=") == "h?|llo"

    def test_emoji_in_plaintext_becomes_two_question_marks(self):
        encrypted = triple_des_encrypt(PRIVATE_KEY, "a\U0001f600b")
        assert triple_des_decrypt(PRIVATE_KEY, encrypted) == "a??b"

    def test_wrong_key_fails(self):
        body = triple_des_encrypt(PRIVATE_KEY, "hello|world")
        with pytest.raises(TicketError) as info:
            triple_des_decrypt("another-key-not-real", body)
        assert info.value.reason == "decrypt_failed"

    def test_bad_padding_fails(self):
        raw = bytearray(base64.b64decode(triple_des_encrypt(PRIVATE_KEY, "hello|world")))
        raw[-1] ^= 0x01
        with pytest.raises(TicketError) as info:
            triple_des_decrypt(PRIVATE_KEY, base64.b64encode(bytes(raw)).decode())
        assert info.value.reason == "decrypt_failed"

    @pytest.mark.parametrize(
        "value",
        [
            "not base64 !!",
            "",
            base64.b64encode(bytes(12)).decode(),
            "AAAA=",
            "SA7lFiPacJ7G7lNUcF9GFg==\n",
            "SA7lFiPacJ7G7lNUcF9GFg",
        ],
    )
    def test_bad_base64_or_length_fails(self, value):
        with pytest.raises(TicketError) as info:
            triple_des_decrypt(PRIVATE_KEY, value)
        assert info.value.reason == "decrypt_failed"

    def test_only_the_canonical_base64_spelling_is_accepted(self):
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        checked = set()
        for length in range(1, 25):
            if checked == {1, 2}:
                break
            text = "x" * length
            canonical = triple_des_encrypt(PRIVATE_KEY, text)
            pad = len(canonical) - len(canonical.rstrip("="))
            if pad == 0 or pad in checked:
                continue
            checked.add(pad)
            assert triple_des_decrypt(PRIVATE_KEY, canonical) == text
            # The last data character holds 2 (one "=") or 4 (two "=") unused bits.
            unused = 2 if pad == 1 else 4
            last = len(canonical) - pad - 1
            used_part = alphabet.index(canonical[last]) >> unused
            variants = 0
            for index, char in enumerate(alphabet):
                if index >> unused != used_part or char == canonical[last]:
                    continue
                variant = canonical[:last] + char + canonical[last + 1 :]
                assert base64.b64decode(variant) == base64.b64decode(canonical)
                with pytest.raises(TicketError) as info:
                    triple_des_decrypt(PRIVATE_KEY, variant)
                assert info.value.reason == "decrypt_failed"
                variants += 1
            assert variants == 2**unused - 1
        assert checked == {1, 2}


@pytest.mark.unit
class TestDecodeTicket:
    def test_decodes_a_net_ticket_with_plus_signs_or_spaces(self):
        assert "+" in NET_UD
        for ud in (NET_UD, NET_UD.replace("+", " ")):
            fields = decode_ticket(ud, PRIVATE_KEY)
            assert (fields.email, fields.user_id, fields.login_time_text, fields.request_ip) == (
                "a.b@vtc.vn",
                "10482",
                "2026-11-20 09:15:00",
                "10.0.0.1",
            )
        assert encode_ticket(**SAMPLE) == NET_UD

    def test_restores_plus_signs_in_a_generated_ticket(self):
        for counter in range(5000):
            data = {**SAMPLE, "email": f"user{counter}@vtc.vn"}
            ud = encode_ticket(**data)
            if "+" not in ud:
                continue
            assert decode_ticket(ud.replace("+", " "), PRIVATE_KEY).email == data["email"]
            return
        pytest.fail("no payload with a plus sign found")

    def test_wrong_inner_key_fails(self):
        wrong_inner = triple_des_encrypt(PRIVATE_KEY + PUBLIC_KEY, "a@vtc.vn|1|2026-11-20 09:15:00|10.0.0.1")
        ud = triple_des_encrypt(PRIVATE_KEY, f"{wrong_inner}|{PUBLIC_KEY}")
        assert reason_of(ud) == "decrypt_failed"

    def test_wrong_private_key_fails(self):
        with pytest.raises(TicketError) as info:
            decode_ticket(NET_UD, "another-key-not-real")
        assert info.value.reason == "decrypt_failed"

    @pytest.mark.parametrize("text", ["no-separator", "a|b|c", "|"])
    def test_wrong_number_of_outer_parts_is_malformed(self, text):
        assert reason_of(triple_des_encrypt(PRIVATE_KEY, text)) == "malformed"

    def test_outer_whitespace_only_part_is_dropped_before_counting(self):
        inner = triple_des_encrypt(PUBLIC_KEY + PRIVATE_KEY, "a@vtc.vn|1|2026-11-20 09:15:00|10.0.0.1")
        ud = triple_des_encrypt(PRIVATE_KEY, f" {inner} |{PUBLIC_KEY}|   ")
        assert decode_ticket(ud, PRIVATE_KEY).user_id == "1"

    def test_three_outer_parts_is_malformed(self):
        inner = triple_des_encrypt(PUBLIC_KEY + PRIVATE_KEY, "a@vtc.vn|1|2026-11-20 09:15:00|10.0.0.1")
        assert reason_of(triple_des_encrypt(PRIVATE_KEY, f"{inner}|{PUBLIC_KEY}|extra")) == "malformed"

    @pytest.mark.parametrize(
        "text",
        [
            "a@vtc.vn|1|2026-11-20 09:15:00",
            "|1|2026-11-20 09:15:00|10.0.0.1",
            "a@vtc.vn|abc|2026-11-20 09:15:00|10.0.0.1",
            # Empty fields are dropped, so the IP moves to index 2 and index 3 is missing.
            "a@vtc.vn|10482||10.0.0.1",
            "a@vtc.vn|10482|2026-11-20 09:15:00|",
            "   |1|2026-11-20 09:15:00|10.0.0.1",
            "a@vtc.vn|1|2026-11-20 09:15:00|   ",
            "a@vtc.vn|   |2026-11-20 09:15:00|10.0.0.1",
        ],
    )
    def test_bad_inner_fields_are_malformed(self, text):
        assert reason_of(outer(text)) == "malformed"

    def test_whitespace_only_time_field_is_kept_as_empty_text(self):
        # A field made of spaces survives the empty-part drop, then trims to empty text.
        fields = decode_ticket(outer("a@vtc.vn|1|   |10.0.0.1"), PRIVATE_KEY)
        assert fields.login_time_text == ""

    def test_trailing_empty_fields_and_extra_fields_are_accepted(self):
        line = "a.b@vtc.vn|10482|2026-11-20 09:15:00|10.0.0.1"
        for text in (f"{line}|", f"{line}||extra", f"{line}|x|y"):
            fields = decode_ticket(outer(text), PRIVATE_KEY)
            assert fields.email == "a.b@vtc.vn"
            assert fields.user_id == "10482"
            assert fields.request_ip == "10.0.0.1"

    def test_fields_are_trimmed_with_the_javascript_whitespace_set(self):
        # Vertical tab is trimmed by JavaScript; the file separator control character is not, although
        # Python str.strip() would remove it.
        fields = decode_ticket(outer("\x0b\x1fa@vtc.vn\x0b|\x0b7\x0b|2026-11-20 09:15:00|10.0.0.1"), PRIVATE_KEY)
        assert fields.email == "\x1fa@vtc.vn"
        assert fields.user_id == "7"

    @pytest.mark.parametrize("user_id", ["-1", "+1", "1.5", "1 2", "9223372036854775808", "99999999999999999999", "١"])
    def test_user_id_must_be_a_valid_int64(self, user_id):
        assert reason_of(outer(f"a@vtc.vn|{user_id}|2026-11-20 09:15:00|10.0.0.1")) == "malformed"

    @pytest.mark.parametrize("user_id", ["9223372036854775807", "0", "0000000000000000001"])
    def test_user_id_accepts_up_to_19_digits_within_int64(self, user_id):
        fields = decode_ticket(outer(f"a@vtc.vn|{user_id}|2026-11-20 09:15:00|10.0.0.1"), PRIVATE_KEY)
        assert fields.user_id == user_id

    def test_emoji_in_plaintext_is_replaced_by_question_marks(self):
        fields = decode_ticket(outer("a\U0001f600@vtc.vn|1|2026-11-20 09:15:00|10.0.0.1"), PRIVATE_KEY)
        assert fields.email == "a??@vtc.vn"

    def test_error_message_holds_only_the_reason(self):
        with pytest.raises(TicketError) as info:
            decode_ticket(NET_UD, "another-key-not-real")
        assert str(info.value) == "decrypt_failed"

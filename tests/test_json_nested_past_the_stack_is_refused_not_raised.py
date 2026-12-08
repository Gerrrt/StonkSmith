# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Every reader of outside JSON refuses deep nesting with its own exception.

``json.loads`` has two ways to say no. Malformed text is a ``ValueError``, which
every reader here caught. An array or object nested past the decoder's stack
guard is a ``RecursionError`` -- not a ValueError, not even an ``Exception``
anyone was looking for -- and on Python 3.14 the guard is a stack size, not the
recursion limit, so it takes about a hundred thousand ``[`` to reach. That is a
100 KB response, which any price feed, MCP server or planted file can send.

Coverage-guided fuzzing (``scripts/fuzz_coverage.py``, written up in
docs/fuzzing-and-sast.md, finding FZ-01) found it escaping seven readers, at
eight call sites:

* ``quotes._series`` -- promises ``QuotesUnavailable``. The manual broker catches
  that per symbol, so one bad quote cost every manual account its valuation.
* ``mcp_client._json``, ``parse_rpc``, ``tool_payload`` -- promise ``McpError``.
* ``OAuthState.from_json`` -- promises ``SignInRequired``.
* ``backup.unpack`` -- promises ``BackupError``, for an archive anyone holding
  the public recipient key can write.
* ``alerts._read_state`` -- promises to read anything as "nothing posted".

Reverting the fix makes every test below fail with RecursionError.
"""

import gzip
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import httpx

from stonksmith.etc import alerts, backup, mcp_client
from stonksmith.helpers import quotes

#: Deep enough for the stack guard with room over it: 10**5 is the measured
#: threshold on 3.14, and this is what the fuzzer used.
DEEP: str = "[" * 200_000


def tarball(members: dict[str, bytes]) -> bytes:
    """
    :param members: Name to content
    :return: A gzipped tarball holding them, as ``backup.pack`` writes one
    :rtype: bytes
    """

    out = io.BytesIO()

    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    return gzip.compress(out.getvalue())


class DeepNestingTests(unittest.TestCase):
    def test_the_decoder_really_raises_recursion_error_here(self) -> None:
        # The premise. If a later Python turns this into a ValueError, the
        # tests below still pass, and this one says why.
        with self.assertRaises(RecursionError):
            json.loads(DEEP)

    def test_a_price_feed_is_quotes_unavailable(self) -> None:
        with self.assertRaises(quotes.QuotesUnavailable):
            quotes.daily_closes(payload=DEEP)

        with self.assertRaises(quotes.QuotesUnavailable):
            quotes.dividend_events(payload=DEEP)

    def test_an_mcp_json_answer_is_mcp_error(self) -> None:
        response = httpx.Response(
            200, headers={"content-type": "application/json"}, content=DEEP.encode()
        )

        with self.assertRaises(mcp_client.McpError):
            mcp_client.parse_rpc(response=response, request_id=1)

    def test_an_mcp_event_stream_skips_the_event(self) -> None:
        good: str = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})
        response = httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {DEEP}\n\ndata: {good}\n\n".encode(),
        )

        self.assertEqual(mcp_client.parse_rpc(response=response, request_id=1)["id"], 1)

    def test_a_tool_answer_is_mcp_error(self) -> None:
        with self.assertRaises(mcp_client.McpError):
            mcp_client.tool_payload(
                result={"content": [{"type": "text", "text": DEEP}]}
            )

    def test_a_wrapped_tool_answer_stays_wrapped(self) -> None:
        # Monarch wraps once more; a wrapper that will not decode is kept as-is.
        self.assertEqual(
            mcp_client.tool_payload(result={"structuredContent": {"result": DEEP}}),
            {"result": DEEP},
        )

    def test_a_stored_sign_in_is_sign_in_required(self) -> None:
        with self.assertRaises(mcp_client.SignInRequired):
            mcp_client.OAuthState.from_json(DEEP)

    def test_a_backup_manifest_is_backup_error(self) -> None:
        with self.assertRaises(backup.BackupError):
            backup.unpack(blob=tarball({backup.MANIFEST: DEEP.encode()}))

    def test_the_alert_state_reads_as_nothing_posted(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "alerts.json"
            path.write_text(DEEP, encoding="utf-8")

            self.assertEqual(alerts.read_posted(path=path, workspace="w"), {})


if __name__ == "__main__":
    unittest.main()

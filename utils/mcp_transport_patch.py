"""Build-time backports for the pinned MCP 1.30.0 transport close races.

Keep stateful sessions and SSE intact. New dependency versions/source hashes must
be reviewed rather than silently patched. Upstream issues: python-sdk #3833/#3651.
"""
import argparse
import base64
import csv
import hashlib
import importlib.metadata
import io
import json
from pathlib import Path

VERSION = '1.30.0'
ORIGINAL_SHA256 = 'bea279ba402b95c1bb3f3c2566db39c972ac76355b80719fb3b8fc356319b29f'
PATCH_ID = 'workerxy-mcp-close-1'
REPLACEMENTS = (
    ('''            except Exception:
                logger.exception("Error in standalone SSE writer")
''', '''            except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                if self._terminated:
                    logger.debug("Standalone SSE stream closed during session termination")
                else:
                    logger.exception("Unexpected standalone SSE stream closure")
            except Exception:
                logger.exception("Error in standalone SSE writer")
'''),
    ('''                await writer.send(session_message)

                return
''', '''                try:
                    await writer.send(session_message)
                except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                    # 202 has already completed. A late notification on a closed
                    # session must not attempt a second HTTP response.
                    if self._terminated:
                        logger.debug("Late notification after session termination")
                    else:
                        logger.warning("Notification stream closed before delivery",
                                       extra={"event": "mcp_notification_closed"})

                return
'''),
)


def patched_source(original):
    if hashlib.sha256(original).hexdigest() != ORIGINAL_SHA256:
        raise ValueError('Pinned MCP transport source changed; compatibility backport needs review')
    text = original.decode('utf-8')
    for old, new in REPLACEMENTS:
        if text.count(old) != 1:
            raise ValueError('MCP transport backport target is ambiguous')
        text = text.replace(old, new, 1)
    compile(text, 'mcp/server/streamable_http.py', 'exec')
    return text.encode('utf-8')


def apply(receipt):
    distribution = importlib.metadata.distribution('mcp')
    if distribution.version != VERSION:
        raise ValueError('MCP transport version changed; compatibility backport needs review')
    relative = 'mcp/server/streamable_http.py'
    target = Path(distribution.locate_file(relative))
    result = patched_source(target.read_bytes())
    record = next(item for item in distribution.files if str(item).endswith('.dist-info/RECORD'))
    record_path = Path(distribution.locate_file(record))
    entries = list(csv.reader(io.StringIO(record_path.read_text())))
    matched = [entry for entry in entries if entry[0] == relative]
    if len(matched) != 1:
        raise ValueError('MCP distribution record is inconsistent')
    digest = hashlib.sha256(result).digest()
    matched[0][1:] = ['sha256=' + base64.urlsafe_b64encode(digest).decode().rstrip('='), str(len(result))]
    output = io.StringIO(newline=''); csv.writer(output).writerows(entries)
    target.write_bytes(result)
    record_path.write_text(output.getvalue())
    proof = {'patch_id': PATCH_ID, 'distribution': 'mcp', 'version': VERSION,
             'source_sha256': ORIGINAL_SHA256, 'patched_sha256': digest.hex(),
             'upstream_issues': ['https://github.com/modelcontextprotocol/python-sdk/issues/3833',
                                 'https://github.com/modelcontextprotocol/python-sdk/issues/3651']}
    Path(receipt).write_text(json.dumps(proof, indent=2)+'\n')
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(apply(args.receipt)))
    except (ValueError, OSError, StopIteration):
        raise SystemExit('MCP compatibility backport failed; verify dependency pin and build inputs') from None

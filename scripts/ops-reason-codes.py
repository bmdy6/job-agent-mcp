#!/usr/bin/env python3
"""Count sanitized reason-code occurrences, never emit log lines or payloads."""
import argparse
from collections import Counter
from datetime import date
import json
import hashlib
from pathlib import Path
import re


KNOWN_CODES = set("""KeyboardInterrupt RuntimeError ValueError TypeError OSError TimeoutError
attachment browser_error collection_timeout daily_limit hourly_limit not_started outside_hours
session_unknown account_type budget_exhausted page_timeout connection_timeout connection_error
ego_startup_failed login_required login_paused risk_control risk_control_paused unexpected_redirect
unverified interrupted receipt_unknown effect_error application_confirmed_greeting_unknown
application_confirmed_attachment_unknown resume_attachment_required resume_flow_unverified
terminated cooldown not_due platform_busy already_running task_space space_unavailable
precheck_error job_closed already_applied freshness_unknown job_unavailable followup_ineligible
disabled not_implemented ok delivery_pending stopped daily_disabled no_progress monitor_missing
monitor_stale daily_not_started no_successful_poll""".split())


def safe_code(code):
    if code in KNOWN_CODES or re.fullmatch(r'browser_(?:space|keepalive|new_page|tabs|shutdown|ready|click|hover|fill|click_projected|read_detail|goto|keyboard_press|evaluate|snapshot|url|waitForSelector|waitForURL|close|screenshot|unknown)_(?:connection|resolve|selector_wait|target_geometry|mouse_move|target_recheck|mouse_down|mouse_up|post_click_observation|keyboard_input|page_operation|unknown)',code):
        return code
    return 'unknown:' + hashlib.sha256(code.encode()).hexdigest()[:12]


def count_codes(paths, start, end):
    counts = Counter()
    undated = Counter()
    for path in sorted(set(paths)):
        stamp = None
        with path.open(errors='replace') as stream:
            for line in stream:
                match = re.match(r'(\d{4}-\d\d-\d\d)[ T]', line)
                if match:
                    stamp = match[1]
                # CLI JSON stdout follows its timestamped run lines in the same file.
                codes = re.findall(r'"(?:reason_code|reason|error)"\s*:\s*"([A-Za-z][A-Za-z0-9_:.,-]{0,99})"', line)
                if stamp is None:
                    undated.update(safe_code(code) for code in codes)
                elif start <= stamp <= end:
                    counts.update(safe_code(code) for code in codes)
    return {'start': start, 'end': end, 'counts': dict(sorted(counts.items())),
            'undated_occurrences_excluded': sum(undated.values()),
            'undated_counts': dict(sorted(undated.items())),
            'method': 'reason_code/reason/error tokens; undated stdout inherits preceding timestamp; occurrences, not unique incidents'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs', type=Path, required=True)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(count_codes(args.logs.glob('*.log*'),args.start.isoformat(),args.end.isoformat()),indent=2))


if __name__ == '__main__':
    main()

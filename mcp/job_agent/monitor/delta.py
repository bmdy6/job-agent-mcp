"""Per-poll staged cursor. A read is acknowledged only with successful ingestion."""
import time


class ConversationCursor:
    def __init__(self, store, platform, backfill_hours):
        self.platform = platform
        cutoff = store.monitor_baseline(platform)
        self.baseline = cutoff is None
        self.since = time.time() - backfill_hours * 3600 if cutoff is None else cutoff
        self.previous = store.monitor_conversations(platform)
        self.catchup = store.monitor_missing_conversations(platform, backfill_hours, unread_only=True)
        if self.catchup:
            # An acknowledged summary is not proof of ingestion. Do not let an
            # old summary stop history pagination before missing replies are read.
            self.since = min(self.since, time.time() - backfill_hours * 3600)
            self.previous = {cid: row for cid, row in self.previous.items() if cid not in self.catchup}
        self.pending = {}
        self.listed = self.selected = 0
        self.raw_messages = self.filtered_events = self.parse_failures = self.filtered_conversations = 0

    def record_messages(self, raw, parsed):
        self.raw_messages += raw
        self.filtered_events += raw-parsed

    def record_parse_failure(self):
        self.parse_failures += 1

    def filter_conversation(self):
        self.filtered_conversations += 1

    def select(self, summary):
        self.listed += 1
        previous = self.previous.get(summary.conversation_id)
        changed = (previous is None or previous['last_message_id'] != summary.last_message_id
                   or (self.platform == 'boss' and summary.last_time is not None and
                       summary.last_time > (previous.get('last_time') or 0)))
        # The first poll only seeds read sessions; unread ones are still opened so a
        # reply that arrives during a deploy is not swallowed (message ids dedupe).
        wanted = summary.unread_count > 0 or summary.conversation_id in self.catchup or (changed and not self.baseline)
        if wanted and summary.last_message_id != '0':
            self.selected += 1
            return True
        self.acknowledge(summary)
        return False

    def acknowledge(self, summary):
        self.pending[summary.conversation_id] = summary

    def commit(self, store):
        store.save_monitor_conversations(self.platform, self.since, self.pending.values())

    def stats(self):
        return dict(sessions=self.listed, selected=self.selected, baseline=self.baseline,
                    listed_conversations=self.listed+self.filtered_conversations,
                    filtered_conversations=self.filtered_conversations, raw_messages=self.raw_messages,
                    filtered_events=self.filtered_events, parse_failures=self.parse_failures)

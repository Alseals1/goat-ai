"""Tests for review suggestions the owner decides: reading them from the review notes, recording each answer, moving
the issue on, posting them to Discord, and the commands from the approvals and research channels. No network."""

import json
import unittest
from datetime import datetime, timezone

from goat import board as fb
from goat import inbox, messenger, suggestions
from goat.discord import DiscordError
from goat.tests.fakes import FakeClient, ME, raw_item
from goat.tests.test_discord_inbox import CHANNEL, FakeBot, NOW, OWNER, OWNER_ID, SHARED, found_for, message

NOTES = """**Suggestions for the owner** · round 1 · 0 must fix, 2 suggestions · tests: 12 pass · CI: pass · merge risk: low

## Findings

- **F1 suggestion** `app/list.py:10`. Missed implication: an empty list shows no hint. Do: add one.
- **F2 suggestion** `app/list.py:30`. With 500 rows the page is slow. Do: page it.
"""


def notes_comment(markdown=NOTES, title="Review notes (round 1)", comment_id=500):
    return {"id": comment_id, "created_at": "2026-11-02T10:00:00Z", "author": "me", "body": fb.render_doc(title, markdown)}


def at_suggestion_review(number=12, comments=None, **kwargs):
    return raw_item(number, stage="review", goat_status="suggestion-review", size="M",
                    comments=[notes_comment()] if comments is None else comments, **kwargs)


def load(client, number=12):
    return fb.GoatItem.from_github(client.get_item(number))


class ReadingTests(unittest.TestCase):
    def test_suggestions_come_from_the_newest_review_notes(self):
        older = notes_comment("- **F1 suggestion** old one", "Review notes (round 1)", 400)
        newer = notes_comment("- **F1 must fix** x\n- **F3 suggestion** `a.py:1`. Do: y.", "Review notes (round 2)", 401)
        item = fb.GoatItem.from_github(at_suggestion_review(comments=[older, newer]))
        self.assertEqual(suggestions.open_suggestions(item), [suggestions.Suggestion("F3", "`a.py:1`. Do: y.")])

    def test_no_review_notes_means_no_suggestions(self):
        item = fb.GoatItem.from_github(at_suggestion_review(comments=[]))
        self.assertEqual(suggestions.open_suggestions(item), [])

    def test_decisions_before_the_newest_notes_do_not_count(self):
        old_decision = {"id": 450, "body": suggestions.decision_comment({"F1": "denied"}, OWNER, "in Discord")}
        item = fb.GoatItem.from_github(at_suggestion_review(comments=[old_decision, notes_comment()]))
        self.assertEqual(suggestions.decisions(item), {})
        self.assertEqual([entry.id for entry in suggestions.undecided(item)], ["F1", "F2"])

    def test_a_damaged_decision_comment_is_ignored(self):
        self.assertEqual(suggestions.parse_decision(suggestions.DECISION_MARKER + "not json -->"), {})
        self.assertEqual(suggestions.parse_decision("plain comment"), {})


class DecideTests(unittest.TestCase):
    def decide(self, client, ids, verdict):
        return suggestions.decide(client, load(client), ids, verdict, OWNER)

    def test_a_partial_answer_is_recorded_and_waits_for_the_rest(self):
        client = FakeClient(at_suggestion_review())
        result = self.decide(client, ["F1"], "approved")
        self.assertEqual((result.run_turn, result.done), (False, False))
        self.assertIn("Still waiting on F2", result.text)
        self.assertIn("goat:suggestion-review", client.labels_of(12))
        self.assertEqual(suggestions.decisions(load(client)), {"F1": "approved"})

    def test_the_last_answer_with_an_approval_sends_it_back_to_implement(self):
        client = FakeClient(at_suggestion_review())
        self.decide(client, ["F1"], "approved")
        client.writes.clear()
        result = self.decide(client, ["F2"], "denied")
        self.assertTrue(result.done and result.run_turn)
        self.assertEqual([l for l in client.labels_of(12) if l.startswith(("goat:", "stage:"))],
                         ["goat:ready", "stage:implement"])
        request = client.comment_bodies(12)[-1]
        self.assertIn("apply the approved review suggestions", request)
        self.assertIn("F1", request)
        self.assertIn("Do not apply F2", request)
        # The decision, then the change request, then the labels: an agent never starts without its request.
        self.assertEqual([kind for kind, _, _ in client.writes], ["comment", "comment", "labels"])

    def test_denying_everything_moves_on_to_merge_review(self):
        client = FakeClient(at_suggestion_review())
        result = self.decide(client, ["ALL"], "denied")
        self.assertTrue(result.done)
        self.assertEqual([l for l in client.labels_of(12) if l.startswith(("goat:", "stage:"))],
                         ["goat:merge-review", "stage:review"])
        self.assertNotIn("Change request", "\n".join(client.comment_bodies(12)))

    def test_all_covers_only_the_ones_still_open(self):
        client = FakeClient(at_suggestion_review())
        self.decide(client, ["F1"], "denied")
        self.decide(client, ["ALL"], "approved")
        self.assertEqual(suggestions.decisions(load(client)), {"F1": "denied", "F2": "approved"})

    def test_an_unknown_id_changes_nothing(self):
        client = FakeClient(at_suggestion_review())
        result = self.decide(client, ["F1", "F9"], "approved")
        self.assertIn("no open suggestion F9", result.text)
        self.assertEqual(client.writes, [])

    def test_no_suggestions_in_the_notes_changes_nothing(self):
        client = FakeClient(at_suggestion_review(comments=[]))
        result = self.decide(client, ["F1"], "approved")
        self.assertFalse(result.run_turn)
        self.assertEqual(client.writes, [])

    def test_the_decision_comment_reads_as_the_owners_words(self):
        body = suggestions.decision_comment({"F1": "approved", "F2": "denied"}, OWNER, "in Discord")
        self.assertNotIn("🤖", body)
        self.assertIn("approved F1; denied F2", body)
        self.assertEqual(suggestions.parse_decision(body), {"F1": "approved", "F2": "denied"})


class CommandTests(unittest.TestCase):
    def apply(self, client, text, number=12):
        command = inbox.parse(text)
        return inbox.apply(command, found_for(client, number), [], SHARED, OWNER, NOW)

    def test_parse(self):
        self.assertEqual(inbox.parse("approve 12 F1 F2"), inbox.Command("suggestions", 12, "approved F1 F2"))
        self.assertEqual(inbox.parse("deny #12: F3, f4 and F5."), inbox.Command("suggestions", 12, "denied F3 F4 F5"))
        self.assertEqual(inbox.parse("Reject 12 all"), inbox.Command("suggestions", 12, "denied ALL"))
        # A bare approve is still a gate approval.
        self.assertEqual(inbox.parse("approve 12").kind, "approve")
        self.assertEqual(inbox.parse("approve 12 looks good").kind, "unclear")

    def test_approve_and_deny_from_discord(self):
        client = FakeClient(at_suggestion_review())
        outcome = self.apply(client, "approve 12 F2")
        self.assertFalse(outcome.run_turn)
        outcome = self.apply(client, "deny 12 F1")
        self.assertTrue(outcome.run_turn)
        self.assertIn("stage:implement", client.labels_of(12))

    def test_a_bare_approve_at_suggestion_review_explains_the_ids(self):
        client = FakeClient(at_suggestion_review())
        outcome = self.apply(client, "approve 12")
        self.assertIn("approve 12 F3", outcome.text)
        self.assertEqual(client.writes, [])

    def test_decisions_are_refused_at_any_other_status(self):
        client = FakeClient(raw_item(12, stage="review", goat_status="merge-review"))
        outcome = self.apply(client, "approve 12 F1")
        self.assertIn("review suggestions", outcome.text)
        self.assertEqual(client.writes, [])

    def test_a_live_claim_blocks_a_decision(self):
        client = FakeClient(at_suggestion_review(claim="review|s1", expires="2099-01-01T00:00:00Z"))
        self.apply(client, "deny 12 all")
        self.assertEqual(client.writes, [])

    def test_send_back_works_at_suggestion_review(self):
        client = FakeClient(at_suggestion_review())
        outcome = self.apply(client, "send back 12: do both, and add a test")
        self.assertTrue(outcome.run_turn)
        self.assertIn("stage:implement", client.labels_of(12))


class QuietInboxTests(unittest.TestCase):
    """The research channel: only suggestion decisions, and silence for everything else."""

    def build(self, *messages):
        self.client = FakeClient(at_suggestion_review())
        self.replies = []
        box = inbox.Inbox(FakeBot(messages), OWNER_ID, lambda: CHANNEL,
                          lambda number: (found_for(self.client, number) if number in self.client.items else [], []),
                          lambda: ([], []), lambda text, message_id: self.replies.append(text), lambda state: None,
                          SHARED, OWNER, lambda line: None, wall=lambda: NOW.timestamp() + 5, clock=lambda: 0.0,
                          started=NOW.timestamp() - 60, state_key="inboxResearch", quiet=True)
        return box

    def test_other_messages_get_no_reply_and_change_nothing(self):
        box = self.build(message("great idea Morgan"), message("approve 12", sequence=1), message("status", sequence=2),
                         message("pause", sequence=3))
        state = {"inboxResearch": {"after": "1"}}
        self.assertFalse(box.poll(state))
        self.assertEqual((self.replies, self.client.writes), ([], []))

    def test_a_decision_is_acted_on_with_its_own_cursor(self):
        box = self.build(message("deny 12 all"))
        state = {"inbox": {"after": "7"}, "inboxResearch": {"after": "1"}}
        self.assertTrue(box.poll(state))
        self.assertIn("goat:merge-review", self.client.labels_of(12))
        self.assertEqual(state["inbox"]["after"], "7")
        self.assertEqual(state["inboxResearch"]["after"], message("deny 12 all")["id"])
        self.assertEqual(len(self.replies), 1)

    def test_inboxes_poll_every_due_member(self):
        both = inbox.Inboxes([None, self.build(message("deny 12 all"))])
        self.assertTrue(both.is_due())
        self.assertTrue(both.poll({"inboxResearch": {"after": "1"}}))
        self.assertIn("goat:merge-review", self.client.labels_of(12))


class FakeWebhook:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, username, content, embed=None):
        if self.fail:
            raise DiscordError("boom")
        self.sent.append((username, content, embed))


class TellTests(unittest.TestCase):
    def tell(self, webhook, client, state, dry_run=False):
        candidates = [("path", fb.GoatItem.from_github(entry)) for entry in client.board_items()]
        return suggestions.tell_suggestions(webhook, candidates, "me", state, lambda path, item: load(client, item.id),
                                            SHARED, "Alandis", NOW, dry_run, lambda line: None)

    def test_posted_once_per_round_with_each_suggestion_and_how_to_answer(self):
        client, hook, state = FakeClient(at_suggestion_review()), FakeWebhook(), {}
        self.assertEqual(self.tell(hook, client, state), 1)
        self.assertEqual(self.tell(hook, client, state), 0)
        username, content, embed = hook.sent[0]
        self.assertIn("Priya", username)
        self.assertIn("2 suggestions", content)
        self.assertIn("**F1**", embed["description"])
        self.assertIn("approve 12 F1", embed["description"])

    def test_a_new_round_is_posted_again_and_decided_ones_are_left_out(self):
        client, hook, state = FakeClient(at_suggestion_review()), FakeWebhook(), {}
        self.tell(hook, client, state)
        client.create_comment(12, suggestions.decision_comment({"F1": "approved"}, OWNER, "in Discord"))
        self.assertEqual(self.tell(hook, client, state), 0)
        client.items[12]["comments"].append(notes_comment(NOTES.replace("round 1", "round 2"), "Review notes (round 2)", 777))
        self.assertEqual(self.tell(hook, client, state), 1)

    def test_a_failed_send_is_tried_again_next_turn(self):
        client, state = FakeClient(at_suggestion_review()), {}
        self.assertEqual(self.tell(FakeWebhook(fail=True), client, state), 0)
        self.assertEqual(self.tell(FakeWebhook(), client, state), 1)

    def test_the_generic_waiting_message_skips_suggestion_review(self):
        client, hook = FakeClient(at_suggestion_review()), FakeWebhook()
        candidates = [("path", load(client))]
        sent = messenger.tell_waiting(hook, candidates, "me", {}, lambda path, item: "", SHARED, "Alandis", NOW, False,
                                      lambda line: None)
        self.assertEqual(sent, 0)


class LabelDoctorTests(unittest.TestCase):
    def test_suggestion_review_belongs_to_the_review_stage(self):
        from goat import doctor
        right = fb.GoatItem.from_github(raw_item(5, stage="review", goat_status="suggestion-review"))
        wrong = fb.GoatItem.from_github(raw_item(5, stage="implement", goat_status="suggestion-review"))
        self.assertEqual(doctor.diagnose(right, "me", NOW), [])
        self.assertEqual([problem.code for problem in doctor.diagnose(wrong, "me", NOW)], ["gate-wrong-stage"])


if __name__ == "__main__":
    unittest.main()

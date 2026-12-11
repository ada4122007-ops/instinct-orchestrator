"""A Telegram room that hands work to the orchestrator.

The room is the interface: the owner writes a task in Telegram, the leader picks the
agent, the agent's answer comes back as a message, and a task is only reported as
done when the orchestrator's verifier accepted it. Nothing here runs work itself -
it hands the task to the queue that already exists and reads the verdict back.

    protocol   one update -> the work it asks for (pure)
    roster     who is in the room (data)
    leader     answer, dispatch, or stage an effect for approval
    queue      inbox directory or loopback HTTP, one interface
    render     every word the room reads
    bridge     the loop, and the state that survives a restart
    api        the four Bot API calls, with the token kept out of every string
"""
from .api import TelegramAPI, TelegramAuthError, TelegramError, split_message
from .bridge import Bridge, State
from .leader import Leader, parse_decision
from .queue import HttpQueue, InboxQueue, QueueError
from .roster import Agent, Roster, RosterError

__all__ = ["TelegramAPI", "TelegramAuthError", "TelegramError", "split_message",
           "Bridge", "State", "Leader", "parse_decision", "HttpQueue", "InboxQueue",
           "QueueError", "Agent", "Roster", "RosterError"]

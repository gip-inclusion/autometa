"""Masks the users of a support ticket: a ticket goes in, its masked texts and their labels come out."""

from .client import MaskedTicket, OutOfTime, TicketNotMasked, mask_ticket
from .outage import MaskingUnavailable
from .ticket import Requester, Zone

__all__ = ["MaskedTicket", "MaskingUnavailable", "OutOfTime", "Requester", "TicketNotMasked", "Zone", "mask_ticket"]

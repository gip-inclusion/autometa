"""Masks the users of a support ticket: a ticket goes in, its masked texts and their labels come out."""

from .client import MaskedTicket, MaskingUnavailable, mask_ticket
from .ticket import Requester, Zone

__all__ = ["MaskedTicket", "MaskingUnavailable", "Requester", "Zone", "mask_ticket"]

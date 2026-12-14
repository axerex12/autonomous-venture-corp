"""Pluggable venture verticals."""

from avc.ventures.base import VenturePlugin, VentureRegistry
from avc.ventures.digital_product import (
    DigitalProductPlugin,
    LemonSqueezyPublisher,
    StripePublisher,
)
from avc.ventures.ecosystem_pack import EcosystemPackPlugin
from avc.ventures.micro_saas import MicroSaaSPlugin
from avc.ventures.polar import PolarPublisher
from avc.ventures.short_video import ShortVideoPlugin, YouTubePublisher
from avc.ventures.wildcard_experiment import WildcardExperimentPlugin

__all__ = [
    "VenturePlugin",
    "VentureRegistry",
    "DigitalProductPlugin",
    "EcosystemPackPlugin",
    "LemonSqueezyPublisher",
    "MicroSaaSPlugin",
    "PolarPublisher",
    "StripePublisher",
    "ShortVideoPlugin",
    "YouTubePublisher",
    "WildcardExperimentPlugin",
]

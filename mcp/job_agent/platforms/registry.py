"""Trusted built-in factories. Construction performs no browser actions.

The declaration is checked-in code, not a dynamic plugin/configuration API.
Exact concrete class checks in DeliveryEngine remain the live trust boundary.
"""
from importlib import import_module
from job_agent.platforms.spec import SPECS


def factory_maps(specs):
    adapters, sources, replies = {}, {}, {}
    for name, spec in specs.items():
        package = f'job_agent.platforms.{spec.module_dir}'
        if spec.adapter_class:
            adapters[name] = getattr(import_module(f'{package}.apply'), spec.adapter_class)
        sources[name] = import_module(f'{package}.search').JobSource
        if spec.reply_source:
            replies[name] = import_module(f'{package}.replies').ReplySource
    return adapters, sources, replies


ADAPTERS, SOURCES, REPLY_SOURCES = factory_maps(SPECS)


def create_adapters(browser, settings):
    return {name: cls(browser, settings.platforms[name]) for name, cls in ADAPTERS.items()}


def create_sources():
    return {name: cls() for name, cls in SOURCES.items()}

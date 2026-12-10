"""Opt-in model-file sharing; never changes disclosure or generation limits."""
import os


def shared_weights_enabled():
    value = os.getenv('KINI_OLLAMA_SHARED_WEIGHTS', '0')
    if value not in {'0', '1'}:
        raise RuntimeError('KINI_OLLAMA_SHARED_WEIGHTS must be 0 or 1')
    return value == '1'


def model_memory_options(options):
    result = dict(options)
    if shared_weights_enabled():
        result['use_mmap'] = True
    return result

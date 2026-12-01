"""Construct argv and environment without shell interpolation."""
import os
from pathlib import Path


def invocation(options):
    command = list(options.command)
    command[0] = str(Path(command[0]).expanduser())
    env = dict(os.environ)
    if options.model.strip():
        if isinstance(options.model_arg, str):
            env[options.model_arg.removeprefix('env:')] = options.model
        else:
            command.extend(arg.replace('{model}', options.model) for arg in options.model_arg)
    return command, env


def fixer_command(options):
    """Keep the supervisor's argv interface; env applies only to the fixer child."""
    command, _ = invocation(options)
    if options.model.strip() and isinstance(options.model_arg, str):
        return ['env', options.model_arg.removeprefix('env:') + '=' + options.model, *command]
    return command

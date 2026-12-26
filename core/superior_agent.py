#!/usr/bin/env python3
"""Superior Agent for Workstation sessions and the legacy terminal entry point."""

import argparse
import sys

from local_agent.agent import SessionRuntime

from .ollama_client import DEFAULT_MODEL, chat as ollama_chat


class SuperiorAgent(SessionRuntime):
    @staticmethod
    def run_terminal(model, input_message=None):
        """Run the standalone terminal command with its single-prompt behavior."""
        def ask(prompt):
            return ollama_chat(messages=[{"role": "user", "content": prompt}], model=model)

        if input_message is not None:
            response = ask(input_message)
            print(response)
            return response

        print(f"Superior Agent · {model}")
        while True:
            try:
                user_input = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if user_input.lower() in ("quit", "exit", "q"):
                return
            if user_input:
                try:
                    print(ask(user_input))
                except (OSError, ValueError) as error:
                    print(f"Napaka: {error}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Stari terminalski Superior Agent")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="alias modela v llama.cpp")
    parser.add_argument("prompt", nargs="?", help="enkratno vprašanje")
    args = parser.parse_args(argv)
    try:
        if args.prompt is not None:
            SuperiorAgent.run_terminal(args.model, input_message=args.prompt)
        elif sys.stdin.isatty():
            SuperiorAgent.run_terminal(args.model)
        else:
            for line in sys.stdin:
                if prompt := line.strip():
                    SuperiorAgent.run_terminal(args.model, input_message=prompt)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as error:
        print(f"Napaka: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

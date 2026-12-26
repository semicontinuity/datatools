"""
CLI for the Telegram assistant service.

Provides click commands for producing raw and LLM-classified topic
discussions from cached Telegram data.
"""
import click

from datatools.tg.assistant.service.cli.topic_discussions_classified import topic_discussions_classified
from datatools.tg.assistant.service.cli.topic_discussions_raw import topic_discussions_raw


@click.group()
def main():
    pass


main.add_command(topic_discussions_classified)
main.add_command(topic_discussions_raw)

if __name__ == "__main__":
    main()

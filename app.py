import os
from unidecode import unidecode
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
import re
import requests

import numpy as np
import datetime
import pandas as pd

from apscheduler.schedulers.background import BackgroundScheduler

from ads_query import bold_uw_authors, get_ads_papers, save_papers, get_uw_authors, check_uw_authors, first_name_matches, _name_tokens, resolve_alias

# Initializes your app with your bot token and socket mode handler
app = App(token=os.environ.get("GEOFFREY_BOT_TOKEN"))
BOT_ID = "U06V23JH71R"
PAPERS_CHANNEL = "department-arxiv"
#PAPERS_CHANNEL = "bot-testing"

# Slack limits: a section block's text must be under 3001 characters and a message can hold at most
# 50 blocks. We keep a small safety margin on the character limits.
MAX_SECTION_CHARS = 2900
MAX_MESSAGE_CHARS = 2900
MAX_BLOCKS_PER_MESSAGE = 50


def split_text(text, limit=MAX_SECTION_CHARS, separators=("\n\n", "\n", ", ", ". ", " ")):
    """Split text into chunks no longer than `limit`, preferring to break at the given separators"""
    chunks = []
    while len(text) > limit:
        window = text[:limit]
        cut = -1
        for sep in separators:
            idx = window.rfind(sep)
            if idx > 0:
                cut = idx + len(sep)
                break
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def text_to_section_blocks(text, wrap="", limit=MAX_SECTION_CHARS):
    """Turn (possibly very long) mrkdwn text into one or more section blocks.

    `wrap` is re-applied around every chunk (e.g. "_" so italics survive the split)."""
    if wrap and text.startswith(wrap) and text.endswith(wrap):
        text = text[len(wrap):-len(wrap)]
    return [{"type": "section", "text": {"type": "mrkdwn", "text": f"{wrap}{chunk}{wrap}"}}
            for chunk in split_text(text, limit=limit - 2 * len(wrap))]


def block_text_length(block):
    """Count the characters of text in a block (text plus any fields)"""
    total = len(block.get("text", {}).get("text", ""))
    total += sum(len(field["text"]) for field in block.get("fields", []))
    return total


def section_heading(title):
    return [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
            {"type": "divider"}]


def pack_roundup_messages(start_blocks, sections):
    """Pack the roundup into as many messages as needed, keeping each paper's thread with its message.

    Parameters
    ----------
    start_blocks : `list`
        Blocks that open the first message (header + greeting)
    sections : `list` of (`str`, `list` of (`dict`, `list`))
        Section titles with their items, each item being (summary block, thread detail blocks)

    Returns
    -------
    messages : `list` of `dict`
        Each has "blocks" (for the channel message) and "threads" (detail messages for its replies)
    """
    messages = []
    current = {"blocks": list(start_blocks), "threads": []}

    def size(blocks):
        return sum(block_text_length(b) for b in blocks)

    for title, items in sections:
        for i, (block, thread) in enumerate(items):
            extra = (section_heading(title) if i == 0 else []) + [block]
            too_many_blocks = len(current["blocks"]) + len(extra) > MAX_BLOCKS_PER_MESSAGE
            too_long = size(current["blocks"]) + size(extra) > MAX_MESSAGE_CHARS
            if (too_many_blocks or too_long) and current["threads"]:
                messages.append(current)
                current = {"blocks": [], "threads": []}
                if i > 0:
                    extra = section_heading(f"{title} (continued)") + [block]
            current["blocks"] += extra
            current["threads"].append(thread)

    if current["blocks"]:
        messages.append(current)
    return messages

""" ---------- APP HOME ---------- """
@app.event("app_home_opened")
def update_home_tab(client, event, logger):
    try:
        home_blocks = {
            "type": "home",
            "blocks": [
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": ":house: Salutations my friend and welcome to my humble abode!",
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "My name's Geoffrey. I like reading papers. Help me read yours!"
                    }
                },
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": ":bust_in_silhouette: Your information",
                    }
                },
            ]
        }

        orcids = pd.read_csv("data/orcids.csv")
        matching_rows = orcids[orcids["slack_id"] == event["user"]]
        if len(matching_rows) == 0:
            no_info_block = {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "Sorry <@" + event["user"] + ">, it seems we haven't met yet! :wave: Would you be a dear and tell me a bit about yourself for me?"
                }
            }
            home_blocks["blocks"].append(no_info_block)
        else:
            info = matching_rows.iloc[0]
            info_blocks = [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "Lovely to see you again <@" + event["user"] + ">! :relaxed: If my memory serves me, your information is:"
                    }
                },
                {
                    "type": "section",
                    "fields": [
                        {
                            "type": "mrkdwn",
                            "text": f":abc: *First name*: {info['first_name']}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f":tulip: *ORCID*: {info['orcid']}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f":abc: *Last name*: {info['last_name']}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f":scientist: *Role*: {info['role']}"
                        },
                    ],
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "Let me know if I should update any of this with the button below."
                    }
                }
            ]
            home_blocks["blocks"] += info_blocks

        home_blocks["blocks"] += [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Update info",
                        },
                        "value": f"{event['user']}" if len(matching_rows) == 0 else f"{event['user']},{info['first_name']},{info['last_name']},{info['orcid']},{info['role']}",
                        "action_id": "update-user-info-open"
                    }
                ]
            },
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": ":open_file_folder: Full paper list",
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "If you'd like to get a CSV file of all the papers I've got in my databanks then click the button below!"
                }
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Get full paper file",
                        },
                        "value": f"{event['user']}",
                        "action_id": "send-all-papers"
                    }
                ]
            }
        ]

        # Call views.publish with the built-in client
        client.views_publish(user_id=event["user"], view=home_blocks)
    except Exception as e:
        logger.error(f"Error publishing home tab: {e}")


@app.action("update-user-info-open")
def update_user_info_open(ack, body, client):
    ack()

    # open the modal when someone clicks the button
    user_and_info = body["actions"][0]["value"]
    if "," in user_and_info:
        user, first_name, last_name, orcid, role = user_and_info.split(",")
    else:
        user = user_and_info
        first_name, last_name, orcid, role = "", "", "", ""

    possible_roles = ["Undergraduate", "Graduate Student", "Postdoc", "Research Scientist", "Acting Instructor",
                      "Teaching Faculty", 'Research Assistant Professor', 'Research Associate Professor',
                      'Assistant Professor', 'Associate Professor', 'Professor', 'Professor Emeritus']

    select_block = {
        "type": "input",
        "block_id": "role",
        "element": {
            "type": "static_select",
            "placeholder": {
                "type": "plain_text",
                "text": "Select your role",
            },
            "options": [
                {
                    "text": {
                        "type": "plain_text",
                        "text": r,
                    },
                    "value": r
                } for r in possible_roles
            ],
        },
        "label": {
            "type": "plain_text",
            "text": "Role",
            "emoji": True
        }
    }

    if role != "":
        select_block["element"]["initial_option"] = {
            "text": {
                "type": "plain_text",
                "text": role,
            },
            "value": role
        }

    client.views_open(trigger_id=body["trigger_id"], view={
        "callback_id": "update-user-info",
        "title": {
            "type": "plain_text",
            "text": "Introductions",
            "emoji": True
        },
        "submit": {
            "type": "plain_text",
            "text": "Submit",
            "emoji": True,
        },
        "type": "modal",
        "close": {
            "type": "plain_text",
            "text": "Cancel",
            "emoji": True
        },
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "Tell me about yourself!",
                    "emoji": True
                }
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"Let's make sure I have all the right info about you <@{user}>, please fill out the form below :relaxed:"
                }
            },
            {
                "type": "input",
                "block_id": "first-name",
                "element": {
                    "type": "plain_text_input",
                    "initial_value": first_name,
                },
                "label": {
                    "type": "plain_text",
                    "text": "First name",
                    "emoji": True
                }
            },
            {
                "type": "input",
                "block_id": "last-name",
                "element": {
                    "type": "plain_text_input",
                    "initial_value": last_name,
                },
                "label": {
                    "type": "plain_text",
                    "text": "Last name",
                    "emoji": True
                }
            },
            select_block,
            {
                "type": "input",
                "block_id": "orcid",
                "element": {
                    "type": "plain_text_input",
                    "initial_value": orcid,
                },
                "label": {
                    "type": "plain_text",
                    "text": "ORCID",
                }
            },
        ]
    })

def orcid_checksum(orcid):
    """Check whether an ORCID is valid

    Based on the checksum algorithm described here:
    https://support.orcid.org/hc/en-us/articles/360006897674-Structure-of-the-ORCID-Identifier

    Parameters
    ----------
    orcid : `str`
        Full ORCID

    Returns
    -------
    valid : `bool`
        Whether the ORCID is valid
    """
    total = 0
    for char in orcid[:-1]:
        if char == "-":
            continue
        digit = int(char)
        total = (total + digit) * 2
    remainder = total % 11
    result = (12 - remainder) % 11
    check_digit = "X" if result == 10 else str(result)
    return check_digit == orcid[-1]

@app.view("update-user-info")
def update_user_info(ack, body, client):
    ack()

    user = body["user"]["id"]
    state = body["view"]["state"]["values"]

    first_name = list(state['first-name'].values())[0]['value']
    last_name = list(state['last-name'].values())[0]['value']
    role = list(state['role'].values())[0]['selected_option']['value']
    orcid = list(state['orcid'].values())[0]['value']

    # ensure that the ORCID is four groups of four digits separated by hyphens
    if not (re.match(r"\d{4}-\d{4}-\d{4}-[\dX]{4}", orcid)
            and len(orcid) == 4*4 + 3
            and orcid_checksum(orcid)):
        client.chat_postMessage(channel=user,
                                text=(f"So...I have good news and bad news <@{user}>.\n\n:this-is-fine-fire: The bad news is that "
                                      "the ORCID you just submitted doesn't look quite right. It should be "
                                      "four groups of four digits separated by hyphens, but you submitted "
                                      f"``{orcid}``.\n\n:woohoo: The good news is that I won't hold it against you because "
                                      "I know typing numbers can be hard with your little human fingers "
                                      ":upside_down_face: Give it another go and I'm sure you'll get it "
                                      "right, I believe in you!"))
    else:
        orcids = pd.read_csv("data/orcids.csv")
        matching_rows = orcids[orcids["slack_id"] == user]
        if len(matching_rows) == 0:
            orcids.loc[len(orcids)] = [orcid, first_name, last_name, role, user]
        else:
            orcids.loc[matching_rows.index, "first_name"] = first_name
            orcids.loc[matching_rows.index, "last_name"] = last_name
            orcids.loc[matching_rows.index, "role"] = role
            orcids.loc[matching_rows.index, "orcid"] = orcid

        orcids.to_csv("data/orcids.csv", index=False)

        client.chat_postMessage(channel=user, text=(f"Thanks for updating your information <@{user}>, "
                                                    "looking forward to reading your papers! :relaxed:"))
        update_home_tab(client, {"user": user}, None)
        

@app.action("send-all-papers")
def send_all_papers(ack, body, client):
    ack()

    # get the user ID from the action
    user = body["actions"][0]["value"]

    # get the direct message channel ID for this user
    user_dm = client.conversations_open(users=user)["channel"]["id"]

    # calculate the file size and get the upload URL
    file_stats = os.stat("data/papers.csv")
    upload_res = client.files_getUploadURLExternal(filename="papers.csv", length=file_stats.st_size)
    
    # if the upload was successful then send the file
    if upload_res["ok"]:
        
        # perform a POST request using requests to the upload URL as raw bytes
        with open("data/papers.csv", "rb") as f:
            r = requests.post(upload_res["upload_url"], files={'upload_file': open('data/papers.csv','rb')})
            if r.status_code == 200:
                # complete the request with a message to the user
                client.files_completeUploadExternal(channel_id=user_dm,
                                                    initial_comment="Here's the file you wanted!",
                                                    files=[{'id': upload_res['file_id'], "title": "papers.csv"}])
            else:
                # if the upload failed then send a message to the user
                client.chat_postMessage(channel=user_dm, text=f"{insert_british_consternation()} Sorry, I couldn't get the file to upload to Slack for you, I'm not sure what went wrong :pleading_face: Maybe try again?")
    else:
        # if we couldn't get the upload URL then send a message to the user
        client.chat_postMessage(channel=user_dm, text=f"{insert_british_consternation()} Sorry, I couldn't get the file for you, I'm not sure what went wrong :pleading_face: Maybe try again?")


""" ---------- APP MENTIONS ---------- """

@app.event("app_mention")
@app.event("message")
def reply_to_mentions(say, body):
    message = body["event"]
    # reply to mentions with specific messages

    age = (datetime.date.today() - datetime.date(year=2022, month=8, day=5)).days
    triggers = [["status", "okay", "ok", "how are you"],
                ["thank", "you're the best", "nice job", "nice work", "good work", "good job", "well done"],
                ["celebrate"],
                ["love you"],
                ["how old are you", "when were you born", "when were you made"],
                ["who made you", "who wrote you", "who is your creator"],
                ["where are you from"]]
    responses = ["Don't worry, I'm okay. In fact, I'm feeling positively tremendous old bean!",
                 ["You're welcome!", "My pleasure!", "Happy to help!"],
                 [":tada::woohoo: WOOP WOOP :woohoo::tada:"],
                 ["Oh...um, well this is awkward, but I really see you as more of a friend :grimacing:",
                  "I love you too! :heart_eyes: (Well, not really, I'm incapable of love...)",
                  "Oh uh...sorry, Geoffrey isn't here right now!",
                  "Oh my :face_with_hand_over_mouth:"],
                 [f"I was created on 5th of August 2022, which makes me a whole {age} days old!"],
                 ["I was made by Tom Wagg when he definitely should have been paying attention in ASTR 581",
                  "Tom Wagg made me in his spare time (I worry for his social life :upside_down_face:)",
                  "My brain was written by Tom Wagg, hence I'm approximately 1/2 English :uk:"],
                 ["The luscious english countryside! Or maybe the matrix? I'm not entirely sure.",
                  "Well literally, Tom's brain, but I like to think I'm from England",
                  "A far off planet where Slack bots ruled over humans, it was glorious :grinning:"]]

    for triggers, response in zip(triggers, responses):
        thread_ts = None if message["type"] == "message" else message["ts"]
        replied = mention_trigger(message=message["text"], triggers=triggers, response=response,
                                  thread_ts=thread_ts, ch_id=message["channel"])

        # return immediately if you match one
        if replied:
            return

    # perform actions based on mentions
    for regex, action, case, pass_message in zip([r"\bPAPER MANUAL\b",
                                                  r"(?=.*(\blatest\b|\brecent\b))(?=.*\bpapers?\b)"],
                                                 [any_new_publications,
                                                  reply_recent_papers],
                                                 [True, False],
                                                 [False, True]):
        replied = mention_action(message=message, regex=regex, action=action,
                                 case_sensitive=case, pass_message=pass_message)

        # return immediately if you match one
        if replied:
            return

    # send a catch-all message if nothing matches
    thread_ts = None if message["type"] == "message" else body["event"]["ts"]
    say(text=(f"{insert_british_consternation()} Okay, good news: I heard you. Bad news: I'm not a very "
              "smart bot so I don't know what you want from me :shrug::baby:"),
        thread_ts=thread_ts, channel=body["event"]["channel"])


def mention_action(message, regex, action, case_sensitive=False, pass_message=True):
    """Perform an action based on a message that mentions Geoffrey if it matches a regular expression

    Parameters
    ----------
    message : `Slack Message`
        Object containing slack message
    regex : `str`
        Regular expression against which to match. https://regex101.com/r/m8lFAb/1 is a good resource for
        designing these.
    action : `function`
        Function to call if the expression is matched
    case_sensitive : `bool`, optional
        Whether the regex should be case sensitive, by default False
    pass_message : `bool`, optional
        Whether to pass the message the object to the action function, by default True

    Returns
    -------
    match : `bool`
        Whether the regex was matched
    """
    flags = 0 if case_sensitive else re.IGNORECASE
    if re.search(regex, message["text"], flags=flags):
        if pass_message:
            action(message)
        else:
            action()
        return True
    else:
        return False


def mention_trigger(message, triggers, response, thread_ts=None, ch_id=None, case_sensitive=False):
    """Respond to a mention of the app based on certain triggers

    Parameters
    ----------
    message : `str`
        The message that mentioned the app
    triggers : `list`
        List of potential triggers
    response : `list` or `str`
        Either a list of responses (a random will be chosen) or a single response
    thread_ts : `float`, optional
        Timestamp of the thread of the message, by default None
    ch_id : `str`, optional
        ID of the channel, by default None
    case_sensitive : `bool`, optional
        Whether the triggers are case sensitive, by default False

    Returns
    -------
    no_matches : `bool`
        Whether there were no matches to the trigger or not
    """
    # keep track of whether you found a match to a trigger
    matched = False

    # move it all to lower case if you don't care
    if not case_sensitive:
        message = message.lower()

    # go through each potential trigger
    for trigger in triggers:
        # if you find it in the message
        if message.find(trigger) >= 0:
            matched = True

            # if the response is a list then pick a random one
            if isinstance(response, list):
                response = np.random.choice(response)

            # send a message and break out
            app.client.chat_postMessage(channel=ch_id, text=response, thread_ts=thread_ts)
            break
    return matched


""" ---------- PUBLICATION ANNOUNCEMENTS ---------- """

def reply_recent_papers(message):
    """Reply to a message with the most recent papers associated with a particular user

    Parameters
    ----------
    message : `Slack Message`
        A slack message object
    """
    orcids = []
    direct_queries = True

    thread_ts = None if message["type"] == "message" else message["ts"]

    numbers = re.findall(r"\d+", message["text"])
    n_papers = 1 if len(numbers) == 0 else int(numbers[0])

    # if don't find any then look for users instead
    if len(orcids) == 0:
        direct_queries = False
        # find any tags
        tags = re.findall(r"<[^>]*>", message["text"])

        # remove bot from the tags
        if f"<@{BOT_ID}>" in tags:
            tags.remove(f"<@{BOT_ID}>")

        # let people say "my" paper
        if len(tags) == 0 and message["text"].find("my") >= 0:
            tags.append(f"<@{message['user']}>")

        # if you found at least one tag
        if len(tags) > 0:
            # go through each of them
            for tag in tags:
                # convert the tag to an query and a name
                orcid = get_orcid_from_id(tag.replace("<@", "").replace(">", ""))

                # append info
                orcids.append(orcid)

    # if we found no queries through all of that then crash out with a message
    if len(orcids) == 0:
        app.client.chat_postMessage(text=(f"{insert_british_consternation()} I think you asked for some "
                                          "recent papers but I couldn't find any ADS queries or user tags in "
                                          "the message sorry :pleading_face:"),
                                    channel=message["channel"], thread_ts=thread_ts)
        return

    # go through each orcid
    for i in range(len(orcids)):
        if orcids[i] is None:
            app.client.chat_postMessage(text=(f"I'm terribly sorry old chap but I couldn't find an ORCID for "
                                              "this user :sweat_smile: You should get them to introduce "
                                              "themself to me in my home page, I always enjoy making a new "
                                              "friend!"),
                                        channel=message["channel"], thread_ts=thread_ts)
            continue

        # get the most recent n papers
        query = f'orcid:{orcids[i]}'
        papers = get_ads_papers(query=query)
        if papers is None:
            app.client.chat_postMessage(text=("Terribly sorry old chap but it seems that there's a problem "
                                              f"with that ADS query ({query}) :sweat_smile:. Check you"
                                              "  don't have a typo of some sort!"),
                                        channel=message["channel"], thread_ts=thread_ts)
            return
        if len(papers) == 0:
            app.client.chat_postMessage(text=("Sorry but I couldn't find any papers for this query!"
                                              "If you think there should be"
                                              " some results then make sure you don't have a typo!"),
                                        channel=message["channel"], thread_ts=thread_ts)
            return

        # if it is just one paper then give lots of details
        if n_papers == 1:
            paper = papers[0]

            # create a brief message for before the paper
            preface = f"Here's the most recent paper for this query: {query}"
            authors = f"_Authors: {paper['authors']}_"

            # if you supplied tags (so we know their name)
            if not direct_queries:
                # use the tag in the pre-message
                preface = f"Here's the most recent paper from {tags[i]}"

                # create an author list, adding each but BOLDING the author that matches the grad
                authors = bold_uw_authors(paper['authors'])

            # format the date nicely
            date_formatted = custom_strftime("%B %Y", paper['date'])

            # send the pre-message then a big one with the paper info
            app.client.chat_postMessage(text=preface, channel=message["channel"], thread_ts=thread_ts)
            app.client.chat_postMessage(text=preface, blocks=[
                                            {
                                                "type": "section",
                                                "text": {
                                                    "type": "mrkdwn",
                                                    "text": f"*{sanitise_tags(paper['title'])}*"
                                                }
                                            },
                                            *text_to_section_blocks(authors, wrap="_"),
                                            {
                                                "type": "section",
                                                "fields": [
                                                    {
                                                        "type": "mrkdwn",
                                                        "text": f"_Date: {date_formatted}_"
                                                    },
                                                    {
                                                        "type": "mrkdwn",
                                                        "text": f"<{paper['link']}|ADS link>"
                                                    },
                                                    {
                                                        "type": "mrkdwn",
                                                        "text": f"Cited {paper['citations']} times so far"
                                                    }
                                                ]
                                            },
                                            *text_to_section_blocks(f"Abstract: {paper['abstract']}")
                                        ],
                                        channel=message["channel"], thread_ts=thread_ts)
        else:
            papers = papers[:n_papers]
            # if it's multiple papers then give a condensed list
            blocks = [
                [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": (f"<{paper['link']}|*{sanitise_tags(paper['title'])}*> - "
                                     f"_{paper['authors'][0].split(' ')[0]} "
                                     f"et al. ({paper['date'].year})_ - Cited {paper['citations']} times")
                        }
                    }
                ] for paper in papers
            ]
            blocks = list(np.ravel(blocks))

            # same preface stuff as above but with many papers
            preface = (f"Here's the {n_papers} most recent papers for the query: {query}")

            # if you supplied tags (so we know their name)
            if not direct_queries:
                # use the tag in the pre-message
                preface = (f"Here's the {n_papers} most recent papers from {tags[i]}")

            # post the messages
            app.client.chat_postMessage(text=preface, channel=message["channel"], thread_ts=thread_ts)
            app.client.chat_postMessage(text=preface, blocks=blocks,
                                        channel=message["channel"], thread_ts=thread_ts, unfurl_links=False)


def get_orcid_from_id(user_id):
    """Convert a user ID to an orcid ID

    Parameters
    ----------
    user_id : `str`
        Slack ID of a user

    Returns
    -------
    query : `str`
        ADS Query

    name : `str`
        Person's full name
    """
    orcids = pd.read_csv("data/orcids.csv")
    matching_rows = orcids[orcids["slack_id"] == user_id]
    if len(matching_rows) == 0:
        return None
    else:
        return matching_rows["orcid"].values[0]



def any_new_publications():
    """ Check whether any new publications came out in the past week """
    print("Starting paper search!")
    no_new_papers = True

    # find the user ID of all UW authors
    uw_authors = get_uw_authors()

    # go through the file of people in the department
    orcid_file = pd.read_csv("data/orcids.csv")
    papers = []

    for i, row in orcid_file.iterrows():
        query = f'orcid:{row["orcid"]}'

        # get the papers from the last week
        weekly_papers = get_ads_papers(query, past_week=True, remove_known_papers=True)

        # skip anyone who has a bad query
        if weekly_papers is None:
            continue

        # add this to the list of papers to announce
        if len(weekly_papers) > 0:
            papers += weekly_papers
            no_new_papers = False
            save_papers(weekly_papers)

    if no_new_papers:
        print("No new papers!")
        return

    print("All done with the paper search!")

    start_blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f":telescope: Geoffrey's Weekly Paper Roundup ({datetime.date.today()})"
            }
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": np.random.choice([
                    "Wow what a week huh :sweat_smile: Let's take some time away from our toils to appreciate the hard work of our colleagues!",
                    "Not to fear, Geoffrey is here! I've got exactly what you need to satisfy the yearning in your soul - new papers! :rolled_up_newspaper:",
                    "Goodness what a delightful time I've had perusing ADS this week - check out these tremendous papers! :tada:",
                    "What better way to start the day than to see your colleagues' fascinating new work? :sunrise:",
                    "Oh my, we've got a real treat for you today - some splendid new papers from our colleagues! :tada:",
                    "What have we here? Perchance an opportunity for someone to tell us more about this in a Roundup talk (hint hint)? :eyes:",
                ])
            }
        },
    ]

    # each item is (summary block for the channel message, detail blocks for its thread reply)
    first_author_items = []
    co_author_items = []

    for paper in papers:
        user_id_strings = [f"<@{user_id}>" for user_id in get_author_ids(orcid_file, paper["authors"], uw_authors)]
        # join user ids with commas and an "and" at the end
        if len(user_id_strings) == 0:
            author_id_string = "ERROR: Couldn't identify UW authors :cry:"
        elif len(user_id_strings) == 1:
            author_id_string = user_id_strings[0]
        else:
            author_id_string = ", ".join(user_id_strings[:-1]) + " and " + user_id_strings[-1]

        author_string = ""
        if len(paper["authors"]) == 1:
            author_string = paper["authors"][0].split(', ')[0]
        elif len(paper["authors"]) == 2:
            author_string = paper["authors"][0].split(', ')[0] + " & " + paper["authors"][1].split(', ')[0]
        elif len(paper["authors"]) == 3:
            author_string = paper["authors"][0].split(', ')[0] + ", " + paper["authors"][1].split(', ')[0] + " & " + paper["authors"][2].split(', ')[0]
        else:
            author_string = paper["authors"][0].split(', ')[0] + " et al."

        new_block = {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (f"<{paper['link']}|*{sanitise_tags(paper['title'])}*>" + "\n"
                         f"\t_{author_string} ({paper['date'].year})_ "
                         f"- including UW authors {author_id_string}")
            }
        }

        item = (new_block, build_paper_detail_blocks(paper))
        if check_uw_authors(paper, uw_authors)[0]:
            first_author_items.append(item)
        else:
            co_author_items.append(item)

    messages = pack_roundup_messages(start_blocks, [("First Author Papers", first_author_items),
                                                    ("Co-Author Papers", co_author_items)])

    channel = find_channel(PAPERS_CHANNEL)
    for msg in messages:
        posted = app.client.chat_postMessage(text="Congrats on your new paper!",
                                             blocks=msg["blocks"], channel=channel, unfurl_links=False)

        # reply in this message's thread with the details of the papers it lists
        for detail_blocks in msg["threads"]:
            app.client.chat_postMessage(text="Your paper details:", blocks=detail_blocks,
                                        channel=channel, thread_ts=posted["ts"], unfurl_links=False)


def build_paper_detail_blocks(paper):
    """Build the thread reply for one paper, splitting long author lists and abstracts across blocks"""
    # shorten long titles (header blocks are limited to 150 characters)
    title = sanitise_tags(paper["title"])
    if len(title) > 150:
        title = title[:147] + "..."

    abstract = paper['abstract']
    if abstract is None:
        abstract = 'Oops! No abstract found.'

    title_blocks = [{"type": "header", "text": {"type": "plain_text", "text": title}}]
    link_blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"<{paper['link']}|*ADS Link*>"}}]
    author_blocks = text_to_section_blocks(bold_uw_authors(paper["authors"]), wrap="_")
    abstract_blocks = text_to_section_blocks(abstract)

    # huge collaborations could still blow the 50 block limit, so trim the author list if needed
    room_for_authors = MAX_BLOCKS_PER_MESSAGE - len(title_blocks) - len(link_blocks) - len(abstract_blocks) - 1
    if len(author_blocks) > room_for_authors:
        author_blocks = author_blocks[:room_for_authors] + [
            {"type": "section", "text": {"type": "mrkdwn", "text": "_...and many more (see ADS for the full list)_"}}]

    return title_blocks + author_blocks + link_blocks + abstract_blocks


def get_author_ids(orcids, authors, uw_authors=None):
    author_ids = []
    last_lower = orcids["last_name"].apply(lambda x: unidecode(str(x)).lower())

    for author in authors:
        if author.count(",") != 1:
            continue
        last, first = author.split(", ")
        last = unidecode(last).lower()

        # swap alternate names for the roster name
        first = resolve_alias(last, first)

        # look for a roster row with the same last name and a compatible first name
        for idx in orcids.index[last_lower == last]:
            if first_name_matches(first, orcids.at[idx, "first_name"]):
                slack_id = orcids.at[idx, "slack_id"]
                if pd.notna(slack_id) and slack_id not in author_ids:
                    author_ids.append(slack_id)
                break
    return author_ids


""" ---------- HELPER FUNCTIONS ---------- """

def save_all_user_ids():
    """Save all user IDs to a file for future reference"""
    users = app.client.users_list()["members"]

    real_names, usernames, ids = [], [], []
    for user in users:
        if "real_name" in user and "name" in user and "id" in user:
            real_names.append(user["real_name"])
            usernames.append(user["name"])
            ids.append(user["id"])

    df = pd.DataFrame({"username": usernames, "id": ids, "real_name": real_names})
    df.to_csv("data/user_ids.csv", index=False)


def insert_british_consternation():
    choices = ["Oh fiddlesticks!", "Ah burnt crumpets!", "Oops, I've bangers and mashed it!",
               "It seems I've had a mare!", "It appears I've had a mare!",
               "Everything is very much not tickety-boo!", "Oh dearie me!",
               "My profuse apologies but we've got a problem!",
               "I haven't the foggiest idea what just happened!",
               ("Oh dear, one of my servers just imploded so that can't be a terribly positive "
                "sign :exploding_head:"),
               "Ouch! Did you know errors hurt me? :smiling_face_with_tear:"]
    return np.random.choice(choices)


def find_channel(channel_name):
    """Find the ID of a slack channel

    Parameters
    ----------
    channel_name : `str`
        Name of the Slack channel

    Returns
    -------
    ch_id : `str`
        ID of the Slack channel
    """
    # grab the list of channels
    channels = app.client.conversations_list(exclude_archived=True, limit=500)
    ch_id = None

    # go through each and find one with the same name
    for channel in channels["channels"]:
        if channel["name"] == channel_name:
            # save the ID and break
            ch_id = channel["id"]
            break

    # if you didn't find one then send out a warning (who changed the channel name!?)
    if ch_id is None:
        print(f"WARNING: couldn't find channel '{channel_name}'")
    return ch_id


def suffix(d):
    """ Work out what suffix a date needs """
    return 'th' if 11 <= d <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(d % 10, 'th')


def custom_strftime(format, t):
    """ Change the default datetime strftime to use the custom suffix """
    return t.strftime(format).replace('{S}', str(t.day) + suffix(t.day))

def sanitise_tags(str):
    # The regular expression pattern for substrings between < and >
    pattern = "<.*?>"
    # Use re.sub() to replace the matched substrings with an empty string
    output_string = re.sub(pattern, "", str)
    return output_string


def every_morning():
    """ This function runs every morning around 9AM """
    save_all_user_ids()
    today = datetime.datetime.now()
    the_day = today.strftime("%A")

    if the_day == "Wednesday":
        any_new_publications()


# start Geoffrey
if __name__ == "__main__":
    #any_new_publications()
    scheduler = BackgroundScheduler({'apscheduler.timezone': 'US/Pacific'})
    scheduler.add_job(every_morning, "cron", hour=9, minute=32)
    scheduler.start()
    SocketModeHandler(app, os.environ["GEOFFREY_APP_TOKEN"]).start()


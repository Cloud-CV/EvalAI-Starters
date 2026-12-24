import json
import os
import time
from urllib.parse import unquote, urlsplit

import requests

from eval_ai_interface import EvalAI_Interface
from evaluate import evaluate

# Remote Evaluation Meta Data
# See https://evalai.readthedocs.io/en/latest/evaluation_scripts.html#writing-remote-evaluation-script
auth_token = os.environ["AUTH_TOKEN"]
evalai_api_server = os.environ["API_SERVER"]
queue_name = os.environ["QUEUE_NAME"]
challenge_pk = os.environ["CHALLENGE_PK"]
save_dir = os.environ.get("SAVE_DIR", "./")


def download(submission, save_dir):
    # The link is private and expires. Do not log it or pass it to evaluate().
    url = submission["input_file"]
    try:
        response = requests.get(url, timeout=60)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        # The original error contains the link, so report only what went wrong.
        reason = type(e).__name__
        if e.response is not None:
            reason = "HTTP {}".format(e.response.status_code)
        raise RuntimeError(
            "Could not download the submission file ({})".format(reason)
        ) from None
    # Its own folder, so a file cannot replace another one with the same name
    submission_dir = os.path.join(
        save_dir, "submission_{}".format(submission["id"])
    )
    os.makedirs(submission_dir, exist_ok=True)
    submission_file_path = os.path.join(
        submission_dir, os.path.basename(unquote(urlsplit(url).path))
    )
    with open(submission_file_path, "wb") as f:
        f.write(response.content)
    return submission_file_path


def attempt(submission):
    """Say which run of the submission this is, so a re-run replaces the old score"""
    return {"evaluation_attempt": submission.get("evaluation_attempt", 0)}


def update_running(evalai, submission):
    status_data = {
        "submission": submission["id"],
        "submission_status": "RUNNING",
        **attempt(submission),
    }
    update_status = evalai.update_submission_status(status_data)


def update_failed(
    evalai, phase_pk, submission, submission_error, stdout="", metadata=""
):
    submission_data = {
        "challenge_phase": phase_pk,
        "submission": submission["id"],
        **attempt(submission),
        "stdout": stdout,
        "stderr": submission_error,
        "submission_status": "FAILED",
        "metadata": metadata,
    }
    update_data = evalai.update_submission_data(submission_data)


def update_finished(
    evalai,
    phase_pk,
    submission,
    result,
    submission_error="",
    stdout="",
    metadata="",
):
    submission_data = {
        "challenge_phase": phase_pk,
        "submission": submission["id"],
        **attempt(submission),
        "stdout": stdout,
        "stderr": submission_error,
        "submission_status": "FINISHED",
        "result": result,
        "metadata": metadata,
    }
    update_data = evalai.update_submission_data(submission_data)


if __name__ == "__main__":
    evalai = EvalAI_Interface(auth_token, evalai_api_server, queue_name, challenge_pk)

    while True:
        # Get the message from the queue
        message = evalai.get_message_from_sqs_queue()
        message_body = message.get("body")
        if message_body:
            submission_pk = message_body.get("submission_pk")
            challenge_pk = message_body.get("challenge_pk")
            phase_pk = message_body.get("phase_pk")
            # Get submission details -- This will contain the input file URL
            submission = evalai.get_submission_by_pk(submission_pk)
            challenge_phase = evalai.get_challenge_phase_by_pk(phase_pk)
            if (
                submission.get("status") == "finished"
                or submission.get("status") == "failed"
                or submission.get("status") == "cancelled"
            ):
                message_receipt_handle = message.get("receipt_handle")
                evalai.delete_message_from_sqs_queue(message_receipt_handle)

            else:
                if submission.get("status") == "submitted":
                    update_running(evalai, submission)
                try:
                    submission_file_path = download(submission, save_dir)
                    results = evaluate(
                        submission_file_path, challenge_phase["codename"]
                    )
                    update_finished(
                        evalai, phase_pk, submission, json.dumps(results["result"])
                    )
                except Exception as e:
                    update_failed(evalai, phase_pk, submission, str(e))
        # Poll challenge queue for new submissions
        time.sleep(60)

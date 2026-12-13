import base64
import json
import logging
import os
import uuid
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def make_response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def get_table():
    table_name = os.environ.get("TICKETS_TABLE")
    endpoint_url = os.environ.get("DYNAMODB_ENDPOINT_URL")

    if not table_name:
        raise RuntimeError("TICKETS_TABLE is not configured")

    # During local SAM runs, stop if the local DynamoDB endpoint is missing.
    # This helps prevent accidentally sending local requests to AWS.
    if os.environ.get("AWS_SAM_LOCAL") == "true" and not endpoint_url:
        raise RuntimeError(
            "Local DynamoDB endpoint is missing; refusing to use AWS"
        )

    options = {
        "region_name": os.environ.get("AWS_REGION", "us-east-2")
    }

    if endpoint_url:
        options["endpoint_url"] = endpoint_url

    logger.info(
        "DynamoDB table=%s endpoint=%s",
        table_name,
        endpoint_url or "AWS",
    )

    return boto3.resource("dynamodb", **options).Table(table_name)


def get_method(event):
    # API Gateway REST API uses httpMethod.
    # This also supports HTTP API event format.
    method = (
        event.get("httpMethod")
        or event.get("requestContext", {}).get("http", {}).get("method", "")
    )
    return method.upper()


def get_route(event):
    # API Gateway normally supplies resource, such as /tickets/{ticket_id}.
    # The path fallback is useful for local example events.
    route = event.get("resource") or event.get("path") or "/"

    if route.startswith("/Prod/"):
        route = route[len("/Prod"):]

    return route.rstrip("/") or "/"


def read_request_body(event):
    body = event.get("body") or "{}"

    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")

    if isinstance(body, dict):
        return body

    parsed_body = json.loads(body)

    if not isinstance(parsed_body, dict):
        raise ValueError("Request body must be a JSON object")

    return parsed_body


def lambda_handler(event, context):
    method = get_method(event)
    route = get_route(event)
    path_parameters = event.get("pathParameters") or {}
    ticket_id = path_parameters.get("ticket_id")

    # Health check does not connect to DynamoDB.
    if method == "GET" and route == "/health":
        return make_response(
            200,
            {"message": "Ticket API is running"},
        )

    try:
        if method == "POST" and route == "/tickets":
            return create_ticket(event)

        if method == "GET" and route == "/tickets":
            return list_tickets(event)

        if method == "GET" and ticket_id:
            return get_ticket(ticket_id)

        if method == "PATCH" and ticket_id:
            return update_ticket(ticket_id, event)

        return make_response(404, {"message": "Route not found"})

    except json.JSONDecodeError:
        return make_response(
            400,
            {"message": "Request body must be valid JSON"},
        )

    except (UnicodeDecodeError, ValueError) as error:
        return make_response(400, {"message": str(error)})

    except ClientError as error:
        error_code = error.response.get("Error", {}).get("Code")

        if error_code == "ConditionalCheckFailedException":
            return make_response(404, {"message": "Ticket not found"})

        logger.exception("DynamoDB request failed")
        return make_response(
            500,
            {"message": "Ticket storage request failed"},
        )

    except Exception:
        logger.exception("Unexpected error")
        return make_response(500, {"message": "Internal server error"})


def create_ticket(event):
    ticket_data = read_request_body(event)

    title = ticket_data.get("title")
    description = ticket_data.get("description")
    priority = ticket_data.get("priority", "medium")

    if not isinstance(title, str) or not title.strip():
        return make_response(400, {"message": "A title is required"})

    if not isinstance(description, str) or not description.strip():
        return make_response(
            400,
            {"message": "A description is required"},
        )

    if not isinstance(priority, str) or priority.lower() not in {
        "low",
        "medium",
        "high",
    }:
        return make_response(
            400,
            {"message": "Priority must be low, medium, or high"},
        )

    ticket = {
        "ticket_id": str(uuid.uuid4()),
        "title": title.strip(),
        "description": description.strip(),
        "priority": priority.lower(),
        "status": "open",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    get_table().put_item(Item=ticket)
    logger.info("Created ticket %s", ticket["ticket_id"])

    return make_response(201, {"ticket": ticket})


def list_tickets(event):
    query_parameters = event.get("queryStringParameters") or {}

    try:
        limit = int(query_parameters.get("limit", "20"))
    except (TypeError, ValueError):
        return make_response(
            400,
            {"message": "limit must be from 1 to 50"},
        )

    if limit < 1 or limit > 50:
        return make_response(
            400,
            {"message": "limit must be from 1 to 50"},
        )

    scan_options = {"Limit": limit}

    cursor = query_parameters.get("cursor")
    if cursor:
        try:
            last_ticket_id = (
                base64.urlsafe_b64decode(cursor.encode("utf-8"))
                .decode("utf-8")
            )
            scan_options["ExclusiveStartKey"] = {
                "ticket_id": last_ticket_id
            }
        except Exception:
            return make_response(400, {"message": "cursor is invalid"})

    result = get_table().scan(**scan_options)
    tickets = result.get("Items", [])

    tickets.sort(
        key=lambda ticket: ticket.get("created_at", ""),
        reverse=True,
    )

    next_cursor = None
    last_key = result.get("LastEvaluatedKey")

    if last_key:
        next_cursor = base64.urlsafe_b64encode(
            last_key["ticket_id"].encode("utf-8")
        ).decode("utf-8")

    return make_response(
        200,
        {
            "tickets": tickets,
            "next_cursor": next_cursor,
        },
    )


def get_ticket(ticket_id):
    result = get_table().get_item(
        Key={"ticket_id": ticket_id}
    )
    ticket = result.get("Item")

    if not ticket:
        return make_response(404, {"message": "Ticket not found"})

    return make_response(200, {"ticket": ticket})


def update_ticket(ticket_id, event):
    ticket_data = read_request_body(event)
    status = ticket_data.get("status")

    allowed_statuses = {"open", "in_progress", "resolved"}

    if not isinstance(status, str) or status not in allowed_statuses:
        return make_response(
            400,
            {
                "message": (
                    "Status must be open, in_progress, or resolved"
                )
            },
        )

    result = get_table().update_item(
        Key={"ticket_id": ticket_id},
        UpdateExpression="SET #ticket_status = :ticket_status",
        ExpressionAttributeNames={
            "#ticket_status": "status",
        },
        ExpressionAttributeValues={
            ":ticket_status": status,
        },
        ConditionExpression="attribute_exists(ticket_id)",
        ReturnValues="ALL_NEW",
    )

    logger.info("Updated ticket %s to %s", ticket_id, status)

    return make_response(
        200,
        {"ticket": result["Attributes"]},
    )
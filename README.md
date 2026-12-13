# Cloud Support Ticket Tracker

A small serverless API for creating, viewing, listing, and updating IT support tickets. The project uses AWS managed services and AWS SAM to deploy its infrastructure.

## How it works

A client sends an HTTP request to API Gateway. For ticket routes, API Gateway checks the sign-in token with Amazon Cognito. If the token is valid, API Gateway sends the request to a Python Lambda function. The function reads or writes the ticket in DynamoDB.

```mermaid
flowchart TD
    Client["Client"] --> API["API Gateway"]
    API --> Auth{"Cognito checks sign-in token"}
    Auth -->|Valid| Lambda["Lambda runs Python handler"]
    Auth -->|Missing or invalid| Denied["401 Unauthorized"]
    Lambda --> DB["DynamoDB stores tickets"]
```

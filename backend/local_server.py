
import os
from http.server import HTTPServer, BaseHTTPRequestHandler

from lambda_function import handle_request
from storage import DynamoDBRoomRepository, PostgresRoomRepository


def build_repository():
    database_url = os.environ.get("DATABASE_URL")

    if database_url:
        print("Using PostgreSQL storage")
        return PostgresRoomRepository(database_url=database_url)

    table_name = os.environ.get("TABLE_NAME", "CircuitBreaker")
    print(f"Using DynamoDB table: {table_name}")
    return DynamoDBRoomRepository(table_name=table_name)


repository = build_repository()


class CircuitBreakerHandler(BaseHTTPRequestHandler):

    def do_OPTIONS(self):
        self.handle_api()

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def handle_api(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""

        event = {
            "httpMethod": self.command,
            "path": self.path,
            "headers": dict(self.headers),
            "body": body.decode("utf-8") if body else None,
        }

        result = handle_request(event, repository)

        self.send_response(result["statusCode"])

        for key, value in result.get("headers", {}).items():
            self.send_header(key, value)

        response_body = result.get("body", "")
        self.end_headers()
        self.wfile.write(response_body.encode("utf-8"))

    def log_message(self, format, *args):
        print(f"[API] {format % args}")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    server = HTTPServer(("0.0.0.0", port), CircuitBreakerHandler)

    print(f"Circuit Breaker API running on port {port}")
    server.serve_forever()

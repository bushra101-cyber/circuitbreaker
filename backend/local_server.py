
from http.server import HTTPServer, BaseHTTPRequestHandler

from lambda_function import handle_request
from storage import DynamoDBRoomRepository

# Connect to the AWS DynamoDB table.
repository = DynamoDBRoomRepository(
    table_name="CircuitBreaker"
)


class CircuitBreakerHandler(BaseHTTPRequestHandler):

    def do_OPTIONS(self):
        self.handle_api()

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def handle_api(self):
        body = ""
        length = int(self.headers.get("Content-Length", 0))

        if length:
            body = self.rfile.read(length).decode("utf-8")

        event = {
            "version": "2.0",
            "rawPath": self.path.split("?")[0],
            "headers": {
                key.lower(): value
                for key, value in self.headers.items()
            },
            "body": body,
            "isBase64Encoded": False,
            "requestContext": {
                "http": {
                    "method": self.command
                }
            }
        }

        result = handle_request(event, repo=repository)

        response_body = result.get("body", "")
        response_bytes = response_body.encode("utf-8")

        self.send_response(result["statusCode"])

        for key, value in result.get("headers", {}).items():
            self.send_header(key, value)

        self.send_header("Content-Length", str(len(response_bytes)))
        self.end_headers()
        self.wfile.write(response_bytes)

    def log_message(self, format, *args):
        print("[API]", format % args)


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 8000), CircuitBreakerHandler)

    print("===================================")
    print(" CIRCUIT BREAKER AWS SERVER")
    print(" Database: AWS DynamoDB")
    print(" Table: CircuitBreaker")
    print(" API: http://127.0.0.1:8000")
    print("===================================")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()

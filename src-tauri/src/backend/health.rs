//! Minimal HTTP health check using only the standard library.
//!
//! It only ever talks to our own backend on 127.0.0.1, with one fixed request,
//! so a full HTTP client library would be unnecessary weight.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

/// Response bodies larger than this are treated as invalid.
const MAX_RESPONSE_BYTES: u64 = 16 * 1024;

/// Call `GET /api/v1/health` with the token and require `200` + `"status":"ok"`.
///
/// Error messages never include the token.
pub fn check(port: u16, token: &str, timeout: Duration) -> Result<(), String> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream =
        TcpStream::connect_timeout(&address, timeout).map_err(|e| format!("could not connect to backend: {e}"))?;
    stream.set_read_timeout(Some(timeout)).map_err(|e| e.to_string())?;
    stream.set_write_timeout(Some(timeout)).map_err(|e| e.to_string())?;

    let request = format!(
        "GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).map_err(|e| format!("could not send health request: {e}"))?;

    let mut response = Vec::new();
    stream
        .take(MAX_RESPONSE_BYTES)
        .read_to_end(&mut response)
        .map_err(|e| format!("could not read health response: {e}"))?;
    parse_response(&response)
}

fn parse_response(response: &[u8]) -> Result<(), String> {
    let text = String::from_utf8_lossy(response);
    let (head, body) = text.split_once("\r\n\r\n").ok_or("malformed HTTP response")?;
    let status_line = head.lines().next().unwrap_or_default();

    let status = status_line.split_whitespace().nth(1).unwrap_or_default();
    if status != "200" {
        return Err(format!("health check returned status {status}"));
    }

    let json: serde_json::Value =
        serde_json::from_str(body.trim()).map_err(|_| "health check returned invalid JSON".to_string())?;
    if json.get("status").and_then(|s| s.as_str()) != Some("ok") {
        return Err("health check did not report status ok".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const OK: &[u8] = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n{\"status\":\"ok\",\"version\":\"0.1.0\"}";

    #[test]
    fn accepts_ok_response() {
        assert!(parse_response(OK).is_ok());
    }

    #[test]
    fn rejects_non_200() {
        let response = b"HTTP/1.1 401 Unauthorized\r\n\r\n{\"error\":{}}";
        assert_eq!(parse_response(response).unwrap_err(), "health check returned status 401");
    }

    #[test]
    fn rejects_wrong_body() {
        assert!(parse_response(b"HTTP/1.1 200 OK\r\n\r\n{\"status\":\"bad\"}").is_err());
        assert!(parse_response(b"HTTP/1.1 200 OK\r\n\r\nnot json").is_err());
        assert!(parse_response(b"garbage").is_err());
    }

    #[test]
    fn connection_refused_is_an_error() {
        // Bind then drop a listener to get a port that is almost certainly closed.
        let port = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
        let error = check(port, "secret-token", Duration::from_millis(500)).unwrap_err();
        assert!(!error.contains("secret-token"));
    }
}

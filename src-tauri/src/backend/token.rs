//! Per-launch API token.
//!
//! 32 bytes from Windows' cryptographically secure random number generator,
//! written as 64 lowercase hex characters (the format the backend requires).
//! The token only ever lives in memory; it is never logged or saved.

use std::io;

use windows_sys::Win32::Security::Cryptography::{BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG};

const TOKEN_BYTES: usize = 32;

pub fn generate() -> io::Result<String> {
    let mut bytes = [0u8; TOKEN_BYTES];
    // SAFETY: the buffer pointer and length describe `bytes` exactly; a null
    // algorithm handle is allowed with BCRYPT_USE_SYSTEM_PREFERRED_RNG.
    let status = unsafe {
        BCryptGenRandom(std::ptr::null_mut(), bytes.as_mut_ptr(), TOKEN_BYTES as u32, BCRYPT_USE_SYSTEM_PREFERRED_RNG)
    };
    // NTSTATUS: negative values are errors.
    if status < 0 {
        return Err(io::Error::other(format!("BCryptGenRandom failed (NTSTATUS {status:#x})")));
    }
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_is_64_lowercase_hex_characters() {
        let token = generate().unwrap();
        assert_eq!(token.len(), 64);
        assert!(token.chars().all(|c| c.is_ascii_digit() || ('a'..='f').contains(&c)));
    }

    #[test]
    fn tokens_are_different_each_time() {
        assert_ne!(generate().unwrap(), generate().unwrap());
    }
}

use std::future::Future;
use std::pin::Pin;
use std::time::Duration;
use thiserror::Error;

pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

#[derive(Error, Debug)]
pub enum HalError {
    #[error("Transport I/O failure: {0}")]
    Io(#[from] std::io::Error),
    #[error("Frame timeout after {0:?}")]
    Timeout(Duration),
    #[error("Framing or checksum mismatch: expected {expected:#04x}, got {actual:#04x}")]
    IntegrityError { expected: u16, actual: u16 },
    #[error("Invalid bit-slice encoding in byte {index}: {raw:#04x}")]
    EncodingError { index: usize, raw: u8 },
    #[error("Hardware or bus isolation fault: {0}")]
    HardwareFault(String),
}

pub type HalResult<T> = Result<T, HalError>;

/// Physical transport link: USB-UART, ADB Socket Bridge, USB Bulk, or Linux RNDIS.
/// Dyn-compatible interface allowing dynamic dispatch via `Box<dyn Transport>`.
pub trait Transport: Send + Sync {
    fn write_raw<'a>(
        &'a mut self,
        payload: &'a [u8],
        inter_byte_delay: Option<Duration>,
    ) -> BoxFuture<'a, HalResult<()>>;

    fn read_raw<'a>(
        &'a mut self,
        buf: &'a mut [u8],
        timeout: Duration,
    ) -> BoxFuture<'a, HalResult<usize>>;
}

impl<T: ?Sized + Transport> Transport for Box<T> {
    fn write_raw<'a>(
        &'a mut self,
        payload: &'a [u8],
        inter_byte_delay: Option<Duration>,
    ) -> BoxFuture<'a, HalResult<()>> {
        (**self).write_raw(payload, inter_byte_delay)
    }

    fn read_raw<'a>(
        &'a mut self,
        buf: &'a mut [u8],
        timeout: Duration,
    ) -> BoxFuture<'a, HalResult<usize>> {
        (**self).read_raw(buf, timeout)
    }
}

/// Machine-specific framing & obfuscation layer (e.g., Jura 4-byte, MDB 9-bit, Jetinno UART)
pub trait MachineProtocol: Send + Sync {
    type Command;
    type TelemetryFrame;

    fn encode_command(&self, cmd: &Self::Command) -> HalResult<Vec<u8>>;
    fn decode_frame(&self, raw: &[u8]) -> HalResult<Self::TelemetryFrame>;
}

pub mod adb;
pub use adb::{AdbBridgeConfig, AdbSerialBridge, AdbSocketEndpoint, AdbStream};

#[cfg(feature = "serial")]
pub mod serial;
#[cfg(feature = "serial")]
pub use serial::{SerialConfig, SerialTransport};

/// Jura 4-Byte Obfuscation Primitives (9600 8N1, ~8 ms gap between 4-byte character groups)
pub mod jura_codec {
    use super::{HalResult, Transport};
    use std::time::Duration;

    /// Carrier base byte with bit 7 set (fallback for any legacy adapter/board).
    pub const CARRIER_DB: u8 = 0b1101_1011;
    /// Canonical Jura 4:1 carrier base byte (bit 7 clear). Required by strict RL78
    /// boards like EF566M (GIGA 6), which silently drop 0xDB groups, and accepted by
    /// classic Jura boards (which ignore bit 7 on RX).
    pub const CARRIER_5B: u8 = 0b0101_1011;
    /// Order in which carriers are tried when auto-negotiating (0x5B first, 0xDB fallback).
    pub const CARRIER_PROBE_ORDER: [u8; 2] = [CARRIER_5B, CARRIER_DB];
    /// Wire bytes per encoded character.
    pub const GROUP_SIZE: usize = 4;

    const PAYLOAD_BITS: u8 = (1 << 2) | (1 << 5);

    /// Clears the payload bit positions so any byte can be used as a carrier base.
    pub const fn normalize_carrier(carrier: u8) -> u8 {
        carrier & !PAYLOAD_BITS
    }

    /// Encodes 1 ASCII byte into 4 UART wire bytes with the canonical 0x5B carrier.
    pub fn encode_byte(byte: u8) -> [u8; 4] {
        encode_byte_with_carrier(byte, CARRIER_5B)
    }

    /// Encodes 1 ASCII byte into 4 UART wire bytes (2 payload bits per wire byte at bit 2 & bit 5).
    pub fn encode_byte_with_carrier(byte: u8, carrier: u8) -> [u8; 4] {
        let base = normalize_carrier(carrier);
        let mut out = [base; 4];
        for (i, slot) in out.iter_mut().enumerate() {
            let b0 = (byte >> (i * 2)) & 0x01;
            let b1 = (byte >> (i * 2 + 1)) & 0x01;
            *slot = base | (b0 << 2) | (b1 << 5);
        }
        out
    }

    /// Writes 4:1 wire data one encoded character (4 bytes) at a time, sleeping
    /// `group_delay` *between* characters (not between every wire byte).
    pub async fn write_paced_groups<T: Transport + ?Sized>(
        transport: &mut T,
        wire: &[u8],
        group_delay: Duration,
    ) -> HalResult<()> {
        if group_delay.is_zero() {
            // No pacing requested: one write, exactly as before grouped pacing existed.
            return transport.write_raw(wire, Some(Duration::ZERO)).await;
        }
        let mut chunks = wire.chunks(GROUP_SIZE).peekable();
        while let Some(chunk) = chunks.next() {
            transport.write_raw(chunk, Some(Duration::ZERO)).await?;
            if chunks.peek().is_some() {
                tokio::time::sleep(group_delay).await;
            }
        }
        Ok(())
    }

    /// Decodes 4 UART wire bytes back into 1 ASCII byte
    pub fn decode_quad(quad: &[u8; 4]) -> HalResult<u8> {
        let mut out: u8 = 0;
        for (i, &wire) in quad.iter().enumerate() {
            let b0 = (wire >> 2) & 0x01;
            let b1 = (wire >> 5) & 0x01;
            out |= (b0 << (i * 2)) | (b1 << (i * 2 + 1));
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::jura_codec;

    #[test]
    fn test_jura_codec_base_mask_and_roundtrip() {
        for b in [0x00u8, 0x26, b'T', b'Y', b':', b'\r', b'\n', 0xFF] {
            let enc = jura_codec::encode_byte(b);
            for &w in &enc {
                assert_eq!(w & !((1 << 2) | (1 << 5)), jura_codec::CARRIER_5B);
            }
            let dec = jura_codec::decode_quad(&enc).unwrap();
            assert_eq!(dec, b);
        }
    }

    #[test]
    fn test_jura_codec_5b_carrier_matches_ef566m_capture() {
        // Verified on a GIGA 6 (EF566M V01.14): "TY:\r\n" with carrier 0x5B.
        let expected: [u8; 20] = [
            0x5b, 0x5f, 0x5f, 0x5f, 0x5f, 0x7b, 0x5f, 0x5f, 0x7b, 0x7b, 0x7f, 0x5b, 0x5f, 0x7f,
            0x5b, 0x5b, 0x7b, 0x7b, 0x5b, 0x5b,
        ];
        let mut got = Vec::new();
        for &b in b"TY:\r\n" {
            let enc = jura_codec::encode_byte_with_carrier(b, jura_codec::CARRIER_5B);
            assert_eq!(jura_codec::decode_quad(&enc).unwrap(), b);
            got.extend_from_slice(&enc);
        }
        assert_eq!(got, expected);
    }
}

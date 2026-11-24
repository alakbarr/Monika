use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum MonikaError {
    NullPointer,
    InvalidLength,
    InvalidDimensions(String),
    InvalidWindow,
    EmptyInput,
    MathError(String),
}

impl fmt::Display for MonikaError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            MonikaError::NullPointer => write!(f, "Null pointer provided to native kernel"),
            MonikaError::InvalidLength => write!(f, "Invalid slice length or buffer size"),
            MonikaError::InvalidDimensions(msg) => write!(f, "Invalid dimensions: {}", msg),
            MonikaError::InvalidWindow => write!(f, "Invalid rolling window or period parameter"),
            MonikaError::EmptyInput => write!(f, "Input slice is empty"),
            MonikaError::MathError(msg) => write!(f, "Mathematical computation error: {}", msg),
        }
    }
}

impl std::error::Error for MonikaError {}

pub type Result<T> = std::result::Result<T, MonikaError>;

#[cfg(test)]
mod tests {
    use super::*;
    use std::error::Error;

    #[test]
    fn test_monika_error_display_and_traits() {
        let cases = [
            (MonikaError::NullPointer, "Null pointer"),
            (MonikaError::InvalidLength, "Invalid slice length"),
            (MonikaError::InvalidDimensions("bad shape".into()), "bad shape"),
            (MonikaError::InvalidWindow, "Invalid rolling window"),
            (MonikaError::EmptyInput, "Input slice is empty"),
            (MonikaError::MathError("div zero".into()), "div zero"),
        ];
        for (err, substr) in cases {
            let msg = err.to_string();
            assert!(msg.contains(substr), "unexpected message: {msg}");
            let cloned = err.clone();
            assert_eq!(err, cloned);
            assert!(format!("{err:?}").len() > 0);
            assert!(err.source().is_none());
        }
    }
}

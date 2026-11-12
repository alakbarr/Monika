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

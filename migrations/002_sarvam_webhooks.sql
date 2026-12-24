-- Sarvam & external webhook event log (non-destructive).

CREATE TABLE IF NOT EXISTS webhook_events (
    id INT AUTO_INCREMENT PRIMARY KEY,
    provider VARCHAR(40) NOT NULL DEFAULT 'sarvam',
    event_type VARCHAR(100) DEFAULT 'unknown',
    event_id VARCHAR(120) DEFAULT NULL,
    signature_valid TINYINT(1) DEFAULT NULL,
    payload_json JSON NOT NULL,
    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_webhook_provider_time (provider, received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

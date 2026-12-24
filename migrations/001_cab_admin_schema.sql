-- Phase 1: Dynamic Cab Management System schema (non-destructive).
-- Preserves existing tables: sessions, cab_bookings, food_orders, conflicts, handoffs.

CREATE TABLE IF NOT EXISTS admin_users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(160) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(120) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'admin',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS vehicle_categories (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    code VARCHAR(40) NOT NULL UNIQUE,
    description VARCHAR(255) DEFAULT NULL,
    icon VARCHAR(40) DEFAULT 'car',
    default_passengers INT NOT NULL DEFAULT 4,
    default_luggage INT NOT NULL DEFAULT 2,
    ac_available TINYINT(1) NOT NULL DEFAULT 1,
    display_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS vehicle_brands (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(80) NOT NULL UNIQUE,
    country VARCHAR(80) DEFAULT 'India',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS vehicle_models (
    id INT AUTO_INCREMENT PRIMARY KEY,
    brand_id INT NOT NULL,
    category_id INT NOT NULL,
    name VARCHAR(100) NOT NULL,
    variant VARCHAR(80) DEFAULT NULL,
    fuel_type VARCHAR(32) DEFAULT 'petrol',
    transmission VARCHAR(32) DEFAULT 'manual',
    passenger_capacity INT NOT NULL DEFAULT 4,
    luggage_capacity INT NOT NULL DEFAULT 2,
    ac_available TINYINT(1) NOT NULL DEFAULT 1,
    avg_mileage DECIMAL(6, 2) DEFAULT NULL,
    image_url VARCHAR(500) DEFAULT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_brand_model (brand_id, name),
    CONSTRAINT fk_model_brand FOREIGN KEY (brand_id) REFERENCES vehicle_brands(id),
    CONSTRAINT fk_model_category FOREIGN KEY (category_id) REFERENCES vehicle_categories(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS vehicles (
    id INT AUTO_INCREMENT PRIMARY KEY,
    vehicle_code VARCHAR(40) NOT NULL UNIQUE,
    model_id INT NOT NULL,
    registration_number VARCHAR(40) NOT NULL UNIQUE,
    year INT DEFAULT NULL,
    color VARCHAR(40) DEFAULT NULL,
    fuel_type VARCHAR(32) DEFAULT NULL,
    insurance_number VARCHAR(80) DEFAULT NULL,
    insurance_expiry DATE DEFAULT NULL,
    puc_expiry DATE DEFAULT NULL,
    permit_expiry DATE DEFAULT NULL,
    fitness_expiry DATE DEFAULT NULL,
    odometer_km INT DEFAULT 0,
    operational_status VARCHAR(32) NOT NULL DEFAULT 'available',
    verification_status VARCHAR(32) NOT NULL DEFAULT 'verified',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_vehicle_status (operational_status),
    CONSTRAINT fk_vehicle_model FOREIGN KEY (model_id) REFERENCES vehicle_models(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS drivers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_code VARCHAR(40) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    mobile VARCHAR(24) NOT NULL UNIQUE,
    email VARCHAR(160) DEFAULT NULL,
    city VARCHAR(80) DEFAULT NULL,
    state VARCHAR(80) DEFAULT NULL,
    licence_number VARCHAR(64) NOT NULL UNIQUE,
    licence_expiry DATE DEFAULT NULL,
    verification_status VARCHAR(32) NOT NULL DEFAULT 'verified',
    availability_status VARCHAR(32) NOT NULL DEFAULT 'offline',
    account_status VARCHAR(32) NOT NULL DEFAULT 'active',
    avg_rating DECIMAL(3, 2) NOT NULL DEFAULT 4.80,
    total_rides INT NOT NULL DEFAULT 0,
    current_lat DECIMAL(10, 6) DEFAULT NULL,
    current_lng DECIMAL(10, 6) DEFAULT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_driver_avail (availability_status),
    INDEX idx_driver_account (account_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_vehicle_assignments (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_id INT NOT NULL,
    vehicle_id INT NOT NULL,
    assigned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    unassigned_at TIMESTAMP NULL DEFAULT NULL,
    remarks VARCHAR(255) DEFAULT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    INDEX idx_assign_driver (driver_id, is_active),
    INDEX idx_assign_vehicle (vehicle_id, is_active),
    CONSTRAINT fk_assign_driver FOREIGN KEY (driver_id) REFERENCES drivers(id),
    CONSTRAINT fk_assign_vehicle FOREIGN KEY (vehicle_id) REFERENCES vehicles(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS service_locations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    city VARCHAR(80) NOT NULL,
    state VARCHAR(80) NOT NULL,
    country VARCHAR(80) NOT NULL DEFAULT 'India',
    zone_name VARCHAR(120) DEFAULT NULL,
    is_airport TINYINT(1) NOT NULL DEFAULT 0,
    service_radius_km DECIMAL(6, 2) NOT NULL DEFAULT 25.00,
    center_lat DECIMAL(10, 6) DEFAULT NULL,
    center_lng DECIMAL(10, 6) DEFAULT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_loc_city (city)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS pricing_rules (
    id INT AUTO_INCREMENT PRIMARY KEY,
    scope_name VARCHAR(120) NOT NULL,
    category_id INT DEFAULT NULL,
    model_id INT DEFAULT NULL,
    location_id INT DEFAULT NULL,
    billing_mode VARCHAR(32) NOT NULL DEFAULT 'distance',
    base_fare DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    min_fare DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    per_km_rate DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    per_min_rate DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    included_km DECIMAL(8, 2) NOT NULL DEFAULT 0.00,
    included_min DECIMAL(8, 2) NOT NULL DEFAULT 0.00,
    waiting_rate_per_min DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    free_waiting_min INT NOT NULL DEFAULT 5,
    night_charge DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    peak_multiplier DECIMAL(5, 2) NOT NULL DEFAULT 1.00,
    airport_surcharge DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    booking_fee DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    platform_fee DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    tax_percent DECIMAL(5, 2) NOT NULL DEFAULT 5.00,
    effective_from DATE DEFAULT NULL,
    effective_until DATE DEFAULT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_pricing_lookup (category_id, model_id, location_id, is_active),
    CONSTRAINT fk_pricing_category FOREIGN KEY (category_id) REFERENCES vehicle_categories(id),
    CONSTRAINT fk_pricing_model FOREIGN KEY (model_id) REFERENCES vehicle_models(id),
    CONSTRAINT fk_pricing_location FOREIGN KEY (location_id) REFERENCES service_locations(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS audit_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    actor VARCHAR(120) NOT NULL DEFAULT 'system',
    action VARCHAR(64) NOT NULL,
    entity_type VARCHAR(64) NOT NULL,
    entity_id VARCHAR(64) DEFAULT NULL,
    details_json JSON DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_audit_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

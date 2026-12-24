-- Phase 3: Driver Working Schedules, Schedule Exceptions, and Future Reservations.
-- Non-destructive, preserves all existing tables and rows.

CREATE TABLE IF NOT EXISTS driver_working_schedules (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_id INT NOT NULL,
    day_of_week TINYINT NOT NULL COMMENT '0=Monday .. 6=Sunday',
    start_time VARCHAR(5) NOT NULL DEFAULT '08:00' COMMENT 'HH:MM 24h local time',
    end_time VARCHAR(5) NOT NULL DEFAULT '22:00' COMMENT 'HH:MM 24h local time (< start_time means overnight shift)',
    is_working_day TINYINT(1) NOT NULL DEFAULT 1,
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_driver_day (driver_id, day_of_week),
    CONSTRAINT fk_sched_driver FOREIGN KEY (driver_id) REFERENCES drivers(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_schedule_exceptions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_id INT NOT NULL,
    start_dt DATETIME NOT NULL,
    end_dt DATETIME NOT NULL,
    exception_type VARCHAR(32) NOT NULL COMMENT 'leave | break | unavailable | extra_hours',
    reason VARCHAR(255) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_exc_driver_range (driver_id, start_dt, end_dt),
    CONSTRAINT fk_exc_driver FOREIGN KEY (driver_id) REFERENCES drivers(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_reservations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    driver_id INT NOT NULL,
    vehicle_id INT NOT NULL,
    booking_id VARCHAR(40) NOT NULL,
    reserved_from DATETIME NOT NULL,
    reserved_until DATETIME NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'active' COMMENT 'active | released | completed | cancelled',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_res_driver_range (driver_id, status, reserved_from, reserved_until),
    INDEX idx_res_vehicle_range (vehicle_id, status, reserved_from, reserved_until),
    INDEX idx_res_booking (booking_id),
    CONSTRAINT fk_res_driver FOREIGN KEY (driver_id) REFERENCES drivers(id) ON DELETE CASCADE,
    CONSTRAINT fk_res_vehicle FOREIGN KEY (vehicle_id) REFERENCES vehicles(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

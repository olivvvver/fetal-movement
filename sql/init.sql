-- 胎动记录：数据库与表结构
-- MySQL 8.0+ / 8.4 LTS

CREATE DATABASE IF NOT EXISTS `fetal_movement`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE `fetal_movement`;

CREATE TABLE IF NOT EXISTS `movement_log` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `moved_at` datetime NOT NULL COMMENT '胎动发生时间（本地时间 +08:00）',
  `note` varchar(255) DEFAULT NULL COMMENT '备注：如 左侧踢动 / 连续打嗝 / 力度强',
  `ip` varchar(45) DEFAULT NULL COMMENT '来源 IP',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '记录写入时间',
  PRIMARY KEY (`id`),
  KEY `idx_moved_at` (`moved_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='胎动时间记录表';

CREATE TABLE IF NOT EXISTS `app_setting` (
  `k` varchar(64) NOT NULL COMMENT '设置键，如 due_date',
  `v` varchar(255) NOT NULL COMMENT '设置值，如 2027-03-06 或 {"am":5,"pm":12,"ev":18}',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`k`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='应用设置表（预产期、时段起始整点等）';

CREATE TABLE IF NOT EXISTS `bowel_records` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `recorded_at` datetime NOT NULL COMMENT '排便发生时间（本地时间 +08:00）',
  `amount` enum('small','medium','large') NOT NULL COMMENT '排便量：small=少 / medium=正常 / large=多',
  PRIMARY KEY (`id`),
  KEY `idx_bowel_recorded_at` (`recorded_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='孕妈排便记录表（只存时间 + 量）';

CREATE TABLE IF NOT EXISTS `contraction_records` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `started_at` datetime NOT NULL COMMENT '宫缩开始时间（本地时间 +08:00）',
  `ended_at` datetime DEFAULT NULL COMMENT '宫缩结束时间；NULL 表示正在进行、尚未点结束',
  PRIMARY KEY (`id`),
  KEY `idx_contraction_started_at` (`started_at`),
  KEY `idx_contraction_open` (`ended_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='宫缩记录表（只存开始/结束时间）';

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
  `recorder` varchar(16) NOT NULL DEFAULT 'mom' COMMENT '记录人：mom / dad',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '记录写入时间',
  PRIMARY KEY (`id`),
  KEY `idx_moved_at` (`moved_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='胎动时间记录表';

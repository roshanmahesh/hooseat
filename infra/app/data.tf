# --- RDS Postgres ------------------------------------------------------------

resource "aws_db_subnet_group" "main" {
  name       = var.project
  subnet_ids = aws_subnet.private[*].id
}

resource "random_password" "db" {
  length  = 32
  special = false # keeps the DATABASE_URL free of characters needing escaping
}

resource "aws_db_instance" "main" {
  identifier     = var.project
  engine         = "postgres"
  engine_version = "16"
  instance_class = var.db_instance_class

  allocated_storage = var.db_allocated_storage
  storage_type      = "gp3"
  storage_encrypted = true

  db_name  = "hooseat"
  username = "hooseat"
  password = random_password.db.result

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false

  # Single AZ to keep cost down. Multi-AZ is the first upgrade for a real
  # launch: Postgres is the source of truth for bookings.
  multi_az = false
  # 1 day keeps demo costs low; use 7+ in production
  backup_retention_period = 1
  # Demo environment: allow `terraform destroy` without a final snapshot.
  # For real data, set deletion_protection = true and skip_final_snapshot = false.
  deletion_protection = false
  skip_final_snapshot = true
  apply_immediately   = true
}

# --- ElastiCache Redis ---------------------------------------------------------

resource "aws_elasticache_subnet_group" "main" {
  name       = var.project
  subnet_ids = aws_subnet.private[*].id
}

# One node, non-clustered. Hold scripts touch several keys at once, which
# requires them on one shard (see app/services/holds.py). Losing this node
# drops holds, rate-limit windows and caches, but never confirmed bookings:
# those live in Postgres, whose constraint is the real double-booking guard.
resource "aws_elasticache_cluster" "main" {
  cluster_id           = var.project
  engine               = "redis"
  engine_version       = "7.1"
  node_type            = var.redis_node_type
  num_cache_nodes      = 1
  parameter_group_name = "default.redis7"
  port                 = 6379
  subnet_group_name    = aws_elasticache_subnet_group.main.name
  security_group_ids   = [aws_security_group.redis.id]
}

# --- Secrets (SSM Parameter Store: free tier, encrypted with the AWS-managed key)

resource "random_password" "jwt" {
  length  = 64
  special = false
}

resource "aws_ssm_parameter" "database_url" {
  name  = "/${var.project}/DATABASE_URL"
  type  = "SecureString"
  value = "postgresql+asyncpg://${aws_db_instance.main.username}:${random_password.db.result}@${aws_db_instance.main.address}:${aws_db_instance.main.port}/${aws_db_instance.main.db_name}"
}

resource "aws_ssm_parameter" "jwt_secret" {
  name  = "/${var.project}/JWT_SECRET"
  type  = "SecureString"
  value = random_password.jwt.result
}

# Application Load Balancer. WebSockets need no special listener: ALB
# upgrades HTTP/1.1 connections with `Upgrade: websocket` natively and keeps
# them pinned to one target for their lifetime.
#
# No HTTPS: there's no custom domain (Decisions), and ACM certificates need
# one. Clients use the ALB's DNS name over HTTP. With a domain, add an ACM
# cert, a 443 listener, and redirect 80 -> 443; tokens shouldn't cross the
# internet in plaintext for a real launch.

resource "aws_lb" "main" {
  name               = var.project
  load_balancer_type = "application"
  subnets            = aws_subnet.public[*].id
  security_groups    = [aws_security_group.alb.id]
  # Idle sockets are closed after 60 s. uvicorn pings WebSocket clients every
  # 20 s (its default), which keeps live-update sockets open, and its HTTP
  # keep-alive (75 s, Dockerfile) outlives this so the ALB never reuses a
  # connection the app already closed (which would surface as 502s).
  idle_timeout = 60
}

resource "aws_lb_target_group" "api" {
  name        = "${var.project}-api"
  port        = 8000
  protocol    = "HTTP"
  vpc_id      = aws_vpc.main.id
  target_type = "ip" # required for Fargate (awsvpc networking)

  # Give in-flight requests 30 s to finish on deploys (default is 300 s).
  deregistration_delay = 30

  health_check {
    # Liveness only. /health (deep check) returns 503 when Redis is down;
    # probing that would have ECS replace every task during a Redis outage,
    # although the API keeps booking via Postgres.
    path                = "/health/live"
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

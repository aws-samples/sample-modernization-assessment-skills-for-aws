#!/usr/bin/env python3
"""Draw the AWS-styled architecture diagram from a diagram graph, without an agent redraw.

The layout is the one an architect draws by hand: in a region, the regional services in one panel on the left (grouped
by purpose under small mono headings: compute and containers, CI/CD, data, integration, security and identity,
observability, AI) and the VPCs beside it; in a VPC, the gateways and VPC-wide aggregates on top, the Availability Zones
as columns of equal width with their subnets stacked in aligned tiers (public first; a subnet with nothing in it is a
short band with its title), then one band per group of resources deployed across several subnets, then the other
VPC-level components. A node is a card: the official service icon on the left, the name in bold beside it, then one or
two short monospace lines of configuration facts and the short resource id; the card's outline says its state (dashed
grey declared, dashed orange proposed, dashed red removal candidate, grey fill external) and a tag names every state
other than observed. A single point of failure (a finding of the review, see diagram.py --findings) gets a dashed red
ring and a short red caption. Zones are the official containers (region, VPC, AZ, subnet) with their badges and fills.
Grouping resources are drawn as containers around what they apply to: a security group is a red dashed frame around
each attached component, a target group or Auto Scaling group a dashed container around its members when they sit in
one zone; each is titled with the resource's name and short id. Members of a group are ordered and placed by the
position of what they connect to, so connectors run short and straight; connectors are orthogonal with rounded bends,
solid for a relationship read from the configuration and dashed for one declared in a template or source only, leave
and enter the cards on the side that needs the fewest bends, keep apart from each other, and carry short uppercase mono
labels on a white plate beside their own line (or numbered markers explained under the legend). Every drawing is laid
out for the report's fixed content width (PAGE_W, shown at 1:1). A graph too large for one drawing is drawn as views,
one per VPC and then the services (see plan_views), after a network overview when the graph has one (VPCs, transit
gateways, peering, VPN and Direct Connect; diagram.py network_overview); a connector to a component of another view is
a chip on the component ("-> Secrets Manager · View 5"), not a line. A header (eyebrow, title, subtitle) and a legend
strip under a hairline complete each view. Every node, group and edge keeps its graph id
as data-node-id / data-group-id / data-edge-id exactly once, so `diagram.py --audit-graph` passes on the result. Icons
are read from the aws-diagram-design companion skill (assets/aws-icons) when it is installed beside this skill or in the
client's skills folder; without it, nodes carry a coloured service tag instead of an icon.

Geometry is checked here, not by looking at a PNG: every label fits its box, every node lies inside its group, no two
nodes overlap, every connector ends at its nodes and runs through no other node or group title. diagram-qa.json
records the checks (a failing check fails the render) and a `readability` measurement: connector crossings, overlaps,
bends, total and longest connector length, drawing size.

  aws_diagram.py --graph diagram-graph.json --output DIR --name as-is [--title "..."] [--note "..."] [--icons DIR]

Text in the drawing (title, legend, group and node labels) is the English draft unless the graph already carries the
output language; localize_artifacts.py redraws translated drawings from <name>.render.json with renderer_words().
"""
import argparse
import hashlib
import heapq
import json
import math
from pathlib import Path
import re
import sys

SANS = "'Amazon Ember','Helvetica Neue',Helvetica,Arial,'Apple SD Gothic Neo','Noto Sans KR',sans-serif"
MONO = "'Amazon Ember Mono',ui-monospace,SFMono-Regular,Menlo,monospace"
INK, MUTED, SOFT, ACCENT, RED, PAPER = "#232F3E", "#545B64", "#7D8998", "#EC7211", "#DD344C", "#FFFFFF"
TEXT_2 = "#414D5C"     # edge labels and legend text: darker than MUTED, on white plates
RULE = "#D5DBDB"       # hairlines (legend separator)
BLUE = "#0972D3"       # connectors declared in a template or source only
CARD_LINE = "#AAB7B8"  # outline of a card in the observed state
EXTERNAL_FILL = "#F2F3F3"

# Every coordinate and size of the layout is a multiple of GRID, and the router's cells are GRID wide with their centres
# on that grid, so a connector between two aligned cards is one straight line.
GRID = 8
# A node is a horizontal card: the official service icon on the left, the name in bold beside it, then one or two short
# monospace lines of configuration facts and the short resource id. Connectors attach to the card's border.
NODE_W = 216           # card width
CARD_PAD = 8           # inside the card, around the icon and the text
ICON = 32              # the service icon, top left in the card
TEXT_X = CARD_PAD + ICON + 8             # the text column starts here inside the card
TEXT_W = NODE_W - TEXT_X - CARD_PAD
NODE_TOP = CARD_PAD    # space above the icon inside the card
LABEL_SIZE, LABEL_LH = 12, 15            # node name: 12 px semibold ink
NODE_DETAIL_SIZE, NODE_DETAIL_LH = 9.5, 12   # configuration facts, mono
EDGE_LABEL_SIZE, EDGE_LABEL_LH = 8.5, 11     # connector labels: short, uppercase, mono
DETAIL_SIZE = EDGE_LABEL_SIZE
LABEL_SPACING = 0.4                      # letter spacing of the uppercase mono labels
MAX_LABEL_LINES, MAX_DETAIL_LINES = 3, 2
ID_SIZE, ID_LH = 9, 12                   # resource ids, in mono
SPOF_PAD = 4                             # the dashed red ring around a single point of failure, outside its card
CAPTION_SIZE, CAPTION_LH = 10, 13        # the red italic caption under that ring
HOP = 5                                  # radius of the bridge a less important connector makes where it crosses another
GROUP_LABEL_SIZE, TITLE_LH = 12, 15
TITLE_MIN_W = 360                         # a zone title wider than its content and this wraps to two lines
WRAP_LABEL_SIZE = 10                     # title of a security group frame or a target group container
HEADING_SIZE = 8.5                       # the purpose headings of the regional services panel, uppercase mono
TITLE_H = 64
MARGIN = 24

# Zone containers: border colour, dash pattern, group badge file (aws-icons/group/<file>), legend text. Official AWS
# convention; FILLS are the official light fills of the subnet containers.
ZONES = {
    "region": ("#00A4A6", "4,4", "Region_32.svg", "Region"),
    "vpc": ("#8C4FFF", None, "Virtual-private-cloud-VPC_32.svg", "VPC"),
    "az": ("#00A4A6", "4,4", None, "Availability Zone"),
    "subnet": ("#00A4A6", None, "Private-subnet_32.svg", "Private subnet"),
    "public-subnet": ("#7AA116", None, "Public-subnet_32.svg", "Public subnet"),
    "subnet-span": ("#00A4A6", "2,4", None, "Resources spanning several subnets"),
    "services": ("#AAB7B8", None, None, "Regional services outside the VPC"),
    "account": ("#E7157B", None, "AWS-Account_32.svg", "AWS account"),
    "cloud": ("#232F3E", None, "AWS-Cloud_32.svg", "AWS Cloud"),
    "security-group": ("#DD344C", "4,4", None, "Security group frame: the component inside is attached to it"),
    "target-group": ("#8C4FFF", "4,4", None, "Target group: the components registered behind it"),
    "autoscaling": ("#ED7100", "4,4", "Auto-Scaling-group_32.svg", "Auto Scaling group"),
    "category": ("#545B64", None, None, "Purpose of the regional services"),
    "other": ("#545B64", None, None, "Group"),
}
FILLS = {"public-subnet": "#F2F6E8", "subnet": "#E6F6F7", "subnet-span": "#F4FAFB", "services": "#FAFAFA"}
WRAP_KINDS = {"security-group", "target-group", "autoscaling"}  # drawn around the components they apply to
SELF_TITLED = {"region", "vpc", "az", "account", "cloud", "services", "category", "other"}  # their title says what they are: no legend line
# Node states: card outline colour, dash pattern, stroke width, legend text. Observed and retained are the plain card.
STATES = {
    "observed": (CARD_LINE, None, 1, "Observed in the account (configuration read by API)"),
    "retained": (CARD_LINE, None, 1, "Retained as it is"),
    "declared": (MUTED, "3,3", 1, "Declared in a template or source; not observed as a resource"),
    "changed": (ACCENT, None, 1, "Existing component the proposal changes"),
    "proposed": (ACCENT, "4,3", 1.2, "Proposed; does not exist yet"),
    "removal_candidate": (RED, "4,3", 1.2, "Candidate for removal"),
    "unresolved": (SOFT, "3,3", 1, "Could not be confirmed from the evidence"),
}
PLAIN_STATES = {"observed", "retained"}  # the plain card, no tag
TAG_ONLY = {"changed"}                   # an existing component the proposal changes: the plain card and its tag
STATE_TAGS = {"proposed": "proposed", "changed": "changed", "removal_candidate": "removal candidate", "unresolved": "unconfirmed", "declared": "declared"}
# Edges to these aggregate nodes (every resource is attached to some security group and route table) are not routed
# lines: a security group attachment is a frame around the source node, a route table attachment a chip on it. The edge
# keeps its id on the frame or chip.
BADGE_TARGETS = {"ec2.security-group", "ec2.route-table", "elbv2.target-group:aggregate"}
EDGE_STATES = {
    "observed_configuration": (MUTED, None, "Configured relationship read from the account (not measured traffic)"),
    "observed": (MUTED, None, "Configured relationship read from the account (not measured traffic)"),
    "declared": (BLUE, "4,3", "Declared in a template or source only; not observed"),
    "proposed": (ACCENT, "5,3", "Proposed path"),
    "unresolved": (SOFT, "2,3", "Unconfirmed path"),
    "no_route": (SOFT, "6,4", "Connected, but no route table read sends traffic over it"),
}
LINK_LEGEND = "Chip under a component: a connection to a component drawn in another view (→ to it, ← from it)"
CHIP_LEGEND = "Chip on a node: attached to the aggregate shown with that tag (route tables)"
SPOF_LEGEND = "Single point of failure (dashed red ring, from the review findings)"
AGGREGATE_LEGEND = "×N aggregate node: one card for N resources, every resource ID kept"
EXTERNAL_LEGEND = "External service, not an in-scope resource"
SPAN_LEGEND = "Resources deployed in every listed subnet / Availability Zone"
SUBNET_LEGEND = {"public-subnet": "Public subnet (routed to an internet gateway)", "subnet": "Private subnet"}

# Node type -> (icon path under aws-icons/, category colour, short tag). Types are collect.py's `service.kind` and
# CloudFormation `AWS::Service::Type`. Unknown types fall back to the service prefix, then to a grey tag.
ICONS = {
    "ec2.instance": ("resource/Compute/Res_Amazon-EC2_Instance_48.svg", "#ED7100", "EC2"),
    "ec2": ("service/Compute/Arch_Amazon-EC2_48.svg", "#ED7100", "EC2"),
    "ec2.nat-gateway": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_NAT-Gateway_48.svg", "#8C4FFF", "NAT"),
    "ec2.internet-gateway": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Internet-Gateway_48.svg", "#8C4FFF", "IGW"),
    "ec2.vpc-endpoint": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Endpoints_48.svg", "#8C4FFF", "VPCE"),
    "ec2.elastic-ip": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Elastic-Network-Adapter_48.svg", "#8C4FFF", "EIP"),
    "ec2.route-table": ("resource/Networking-Content-Delivery/Res_Amazon-Route-53_Route-Table_48.svg", "#8C4FFF", "RT"),
    "ec2.security-group": ("resource/General-Icons/Res_Shield_48_Light.svg", "#DD344C", "SG"),
    "ec2.flow-log": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Flow-Logs_48.svg", "#8C4FFF", "Flow"),
    "ec2.volume": ("resource/Storage/Res_Amazon-Elastic-Block-Store_Volume_48.svg", "#7AA116", "EBS"),
    "ec2.vpn-gateway": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_VPN-Gateway_48.svg", "#8C4FFF", "VPN"),
    "ec2.transit-gateway": ("service/Networking-Content-Delivery/Arch_AWS-Transit-Gateway_48.svg", "#8C4FFF", "TGW"),
    "ec2.vpc": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Virtual-private-cloud-VPC_48.svg", "#8C4FFF", "VPC"),
    "ec2.vpc-peering": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Peering-Connection_48.svg", "#8C4FFF", "PCX"),
    "ec2.transit-gateway-attachment": ("resource/Networking-Content-Delivery/Res_AWS-Transit-Gateway_Attachment_48.svg", "#8C4FFF", "TGW"),
    "ec2.customer-gateway": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_Customer-Gateway_48.svg", "#8C4FFF", "CGW"),
    "ec2.vpn-connection": ("resource/Networking-Content-Delivery/Res_Amazon-VPC_VPN-Connection_48.svg", "#8C4FFF", "VPN"),
    "directconnect.gateway": ("resource/Networking-Content-Delivery/Res_AWS-Direct-Connect_Gateway_48.svg", "#8C4FFF", "DXGW"),
    "directconnect": ("service/Networking-Content-Delivery/Arch_AWS-Direct-Connect_48.svg", "#8C4FFF", "DX"),
    "autoscaling.group": ("resource/Compute/Res_Amazon-EC2_Auto-Scaling_48.svg", "#ED7100", "ASG"),
    "ecs.cluster": ("service/Containers/Arch_Amazon-Elastic-Container-Service_48.svg", "#ED7100", "ECS"),
    "ecs.service": ("resource/Containers/Res_Amazon-Elastic-Container-Service_Service_48.svg", "#ED7100", "ECS"),
    "ecs.task-definition": ("resource/Containers/Res_Amazon-Elastic-Container-Service_Task_48.svg", "#ED7100", "Task"),
    "ecs": ("service/Containers/Arch_Amazon-Elastic-Container-Service_48.svg", "#ED7100", "ECS"),
    "eks.cluster": ("service/Containers/Arch_Amazon-Elastic-Kubernetes-Service_48.svg", "#ED7100", "EKS"),
    "eks.nodegroup": ("resource/Compute/Res_Amazon-EC2_Instances_48.svg", "#ED7100", "Nodes"),
    "eks": ("service/Containers/Arch_Amazon-Elastic-Kubernetes-Service_48.svg", "#ED7100", "EKS"),
    "elbv2.ip-targets": ("resource/Containers/Res_Amazon-Elastic-Kubernetes-Service_EKS-on-Outposts_48.svg", "#ED7100", "Pods"),
    "ecr.repository": ("service/Containers/Arch_Amazon-Elastic-Container-Registry_48.svg", "#ED7100", "ECR"),
    "lambda.function": ("resource/Compute/Res_AWS-Lambda_Lambda-Function_48.svg", "#ED7100", "Fn"),
    "lambda": ("service/Compute/Arch_AWS-Lambda_48.svg", "#ED7100", "Lambda"),
    "elbv2.load-balancer": ("resource/Networking-Content-Delivery/Res_Elastic-Load-Balancing_Application-Load-Balancer_48.svg", "#8C4FFF", "ALB"),
    "elbv2.target-group": ("resource/General-Icons/Res_Servers_48_Light.svg", "#8C4FFF", "TG"),
    "elbv2": ("service/Networking-Content-Delivery/Arch_Elastic-Load-Balancing_48.svg", "#8C4FFF", "ELB"),
    "rds.db-instance": ("resource/Databases/Res_Amazon-Aurora-Instance_48.svg", "#C925D1", "DB"),
    "rds.instance": ("resource/Databases/Res_Amazon-Aurora-Instance_48.svg", "#C925D1", "DB"),
    "rds.cluster": ("service/Databases/Arch_Amazon-Aurora_48.svg", "#C925D1", "Aurora"),
    "rds.db-cluster": ("service/Databases/Arch_Amazon-Aurora_48.svg", "#C925D1", "Aurora"),
    "rds": ("service/Databases/Arch_Amazon-RDS_48.svg", "#C925D1", "RDS"),
    "elasticache.replication-group": ("service/Databases/Arch_Amazon-ElastiCache_48.svg", "#C925D1", "Cache"),
    "elasticache.cluster": ("service/Databases/Arch_Amazon-ElastiCache_48.svg", "#C925D1", "Cache"),
    "elasticache": ("service/Databases/Arch_Amazon-ElastiCache_48.svg", "#C925D1", "Cache"),
    "dynamodb.table": ("resource/Databases/Res_Amazon-DynamoDB_Table_48.svg", "#C925D1", "DDB"),
    "dynamodb": ("service/Databases/Arch_Amazon-DynamoDB_48.svg", "#C925D1", "DDB"),
    "opensearch.domain": ("service/Analytics/Arch_Amazon-OpenSearch-Service_48.svg", "#8C4FFF", "OS"),
    "s3.bucket": ("resource/Storage/Res_Amazon-Simple-Storage-Service_Bucket_48.svg", "#7AA116", "S3"),
    "s3": ("service/Storage/Arch_Amazon-Simple-Storage-Service_48.svg", "#7AA116", "S3"),
    "efs.file-system": ("service/Storage/Arch_Amazon-EFS_48.svg", "#7AA116", "EFS"),
    "backup.plan": ("service/Storage/Arch_AWS-Backup_48.svg", "#7AA116", "Backup"),
    "backup.vault": ("resource/Storage/Res_AWS-Backup_Backup-Vault_48.svg", "#7AA116", "Vault"),
    "codepipeline.pipeline": ("service/Developer-Tools/Arch_AWS-CodePipeline_48.svg", "#C925D1", "Pipe"),
    "codebuild.project": ("service/Developer-Tools/Arch_AWS-CodeBuild_48.svg", "#C925D1", "Build"),
    "codecommit.repository": ("service/Developer-Tools/Arch_AWS-CodeCommit_48.svg", "#C925D1", "Repo"),
    "codedeploy.application": ("service/Developer-Tools/Arch_AWS-CodeDeploy_48.svg", "#C925D1", "Deploy"),
    "sns.topic": ("resource/Application-Integration/Res_Amazon-Simple-Notification-Service_Topic_48.svg", "#E7157B", "SNS"),
    "sqs.queue": ("resource/Application-Integration/Res_Amazon-Simple-Queue-Service_Queue_48.svg", "#E7157B", "SQS"),
    "events.rule": ("resource/Application-Integration/Res_Amazon-EventBridge_Rule_48.svg", "#E7157B", "Rule"),
    "stepfunctions.state-machine": ("service/Application-Integration/Arch_AWS-Step-Functions_48.svg", "#E7157B", "SFN"),
    "cloudwatch.alarm": ("resource/Management-Governance/Res_Amazon-CloudWatch_Alarm_48.svg", "#E7157B", "Alarm"),
    "cloudwatch.dashboard": ("service/Management-Tools/Arch_Amazon-CloudWatch_48.svg", "#E7157B", "Dash"),
    "logs.group": ("resource/Management-Governance/Res_Amazon-CloudWatch_Logs_48.svg", "#E7157B", "Logs"),
    "secretsmanager.secret": ("service/Security-Identity/Arch_AWS-Secrets-Manager_48.svg", "#DD344C", "Secret"),
    "kms.alias": ("service/Security-Identity/Arch_AWS-Key-Management-Service_48.svg", "#DD344C", "KMS"),
    "kms.key": ("service/Security-Identity/Arch_AWS-Key-Management-Service_48.svg", "#DD344C", "KMS"),
    "acm.certificate": ("service/Security-Identity/Arch_AWS-Certificate-Manager_48.svg", "#DD344C", "ACM"),
    "wafv2.web-acl": ("service/Security-Identity/Arch_AWS-WAF_48.svg", "#DD344C", "WAF"),
    "cognito.user-pool": ("service/Security-Identity/Arch_Amazon-Cognito_48.svg", "#DD344C", "Cognito"),
    "iam.role": ("resource/Security-Identity/Res_AWS-Identity-Access-Management_Role_48.svg", "#DD344C", "Role"),
    "iam": ("service/Security-Identity/Arch_AWS-Identity-and-Access-Management_48.svg", "#DD344C", "IAM"),
    "secretsmanager": ("service/Security-Identity/Arch_AWS-Secrets-Manager_48.svg", "#DD344C", "Secret"),
    "inspector": ("service/Security-Identity/Arch_Amazon-Inspector_48.svg", "#DD344C", "Insp"),
    "codebuild": ("service/Developer-Tools/Arch_AWS-CodeBuild_48.svg", "#C925D1", "Build"),
    "codecommit": ("service/Developer-Tools/Arch_AWS-CodeCommit_48.svg", "#C925D1", "Repo"),
    "codepipeline": ("service/Developer-Tools/Arch_AWS-CodePipeline_48.svg", "#C925D1", "Pipe"),
    "ecr": ("service/Containers/Arch_Amazon-Elastic-Container-Registry_48.svg", "#ED7100", "ECR"),
    "events": ("service/Application-Integration/Arch_Amazon-EventBridge_48.svg", "#E7157B", "Events"),
    "sns": ("service/Application-Integration/Arch_Amazon-Simple-Notification-Service_48.svg", "#E7157B", "SNS"),
    "sqs": ("service/Application-Integration/Arch_Amazon-Simple-Queue-Service_48.svg", "#E7157B", "SQS"),
    "cloudwatch": ("service/Management-Tools/Arch_Amazon-CloudWatch_48.svg", "#E7157B", "CW"),
    "cloudwatch.logs": ("resource/Management-Governance/Res_Amazon-CloudWatch_Logs_48.svg", "#E7157B", "Logs"),
    "logs": ("resource/Management-Governance/Res_Amazon-CloudWatch_Logs_48.svg", "#E7157B", "Logs"),
    "athena": ("service/Analytics/Arch_Amazon-Athena_48.svg", "#8C4FFF", "Athena"),
    "redshift": ("service/Analytics/Arch_Amazon-Redshift_48.svg", "#8C4FFF", "Redshift"),
    "glue": ("service/Analytics/Arch_AWS-Glue_48.svg", "#8C4FFF", "Glue"),
    "ssm": ("service/Management-Tools/Arch_AWS-Systems-Manager_48.svg", "#E7157B", "SSM"),
    "client": ("resource/General-Icons/Res_Client_48_Light.svg", "#232F3E", "Client"),
    "external.client": ("resource/General-Icons/Res_Client_48_Light.svg", "#232F3E", "Client"),
    "general": ("resource/General-Icons/Res_Generic-Application_48_Light.svg", "#232F3E", "App"),
    "generic": ("resource/General-Icons/Res_Generic-Application_48_Light.svg", "#232F3E", "App"),
    "unknown": ("resource/General-Icons/Res_Generic-Application_48_Light.svg", "#7D8998", "?"),
    "apigateway.rest-api": ("service/Networking-Content-Delivery/Arch_Amazon-API-Gateway_48.svg", "#8C4FFF", "API"),
    "apigatewayv2.api": ("service/Networking-Content-Delivery/Arch_Amazon-API-Gateway_48.svg", "#8C4FFF", "API"),
    "cloudfront.distribution": ("service/Networking-Content-Delivery/Arch_Amazon-CloudFront_48.svg", "#8C4FFF", "CDN"),
    "route53.hosted-zone": ("service/Networking-Content-Delivery/Arch_Amazon-Route-53_48.svg", "#8C4FFF", "R53"),
    "kinesis.stream": ("service/Analytics/Arch_Amazon-Kinesis-Data-Streams_48.svg", "#8C4FFF", "Kinesis"),
    "firehose.delivery-stream": ("service/Analytics/Arch_Amazon-Data-Firehose_48.svg", "#8C4FFF", "Firehose"),
    "kafka.cluster": ("service/Analytics/Arch_Amazon-Managed-Streaming-for-Apache-Kafka_48.svg", "#8C4FFF", "MSK"),
    "glue.database": ("service/Analytics/Arch_AWS-Glue_48.svg", "#8C4FFF", "Glue"),
    "glue.job": ("service/Analytics/Arch_AWS-Glue_48.svg", "#8C4FFF", "Glue"),
    "athena.workgroup": ("service/Analytics/Arch_Amazon-Athena_48.svg", "#8C4FFF", "Athena"),
    "redshift.cluster": ("service/Analytics/Arch_Amazon-Redshift_48.svg", "#8C4FFF", "Redshift"),
    "bedrock.agent": ("service/Artificial-Intelligence/Arch_Amazon-Bedrock_48.svg", "#01A88D", "Bedrock"),
    "bedrock.knowledge-base": ("service/Artificial-Intelligence/Arch_Amazon-Bedrock_48.svg", "#01A88D", "KB"),
    "bedrock": ("service/Artificial-Intelligence/Arch_Amazon-Bedrock_48.svg", "#01A88D", "Bedrock"),
    "sagemaker.endpoint": ("service/Artificial-Intelligence/Arch_Amazon-SageMaker-AI_48.svg", "#01A88D", "SM"),
    "iot.thing": ("service/Internet-of-Things/Arch_AWS-IoT-Core_48.svg", "#7AA116", "IoT"),
    "ssm.parameter": ("service/Management-Tools/Arch_AWS-Systems-Manager_48.svg", "#E7157B", "SSM"),
    "internet": ("resource/General-Icons/Res_Internet_48_Light.svg", INK, "Net"),
    "users": ("resource/General-Icons/Res_Users_48_Light.svg", INK, "Users"),
}
CFN_TO_TYPE = {
    "AWS::ElastiCache::ReplicationGroup": "elasticache.replication-group", "AWS::ElastiCache::CacheCluster": "elasticache.cluster",
    "AWS::ElastiCache::ServerlessCache": "elasticache", "AWS::ECR::Repository": "ecr.repository", "AWS::CodePipeline::Pipeline": "codepipeline.pipeline",
    "AWS::CodeBuild::Project": "codebuild.project", "AWS::CodeCommit::Repository": "codecommit.repository", "AWS::SecretsManager::Secret": "secretsmanager.secret",
    "AWS::EKS::Nodegroup": "eks.nodegroup", "AWS::SQS::Queue": "sqs.queue", "AWS::Lambda::Function": "lambda.function", "AWS::DynamoDB::Table": "dynamodb.table",
    "AWS::Kinesis::Stream": "kinesis.stream", "AWS::StepFunctions::StateMachine": "stepfunctions.state-machine", "AWS::ApiGateway::RestApi": "apigateway.rest-api",
    "AWS::ApiGatewayV2::Api": "apigatewayv2.api", "AWS::CloudFront::Distribution": "cloudfront.distribution", "AWS::EFS::FileSystem": "efs.file-system",
    "AWS::OpenSearchService::Domain": "opensearch.domain", "AWS::MSK::Cluster": "kafka.cluster", "AWS::Cognito::UserPool": "cognito.user-pool",
    "AWS::CloudWatch::Dashboard": "cloudwatch.dashboard", "AWS::Bedrock::Agent": "bedrock.agent", "AWS::Bedrock::KnowledgeBase": "bedrock.knowledge-base",
    "AWS::AutoScaling::AutoScalingGroup": "autoscaling.group", "AWS::ECS::Service": "ecs.service", "AWS::ECS::Cluster": "ecs.cluster",
    "AWS::EKS::Cluster": "eks.cluster", "AWS::RDS::DBCluster": "rds.db-cluster", "AWS::RDS::DBInstance": "rds.db-instance", "AWS::S3::Bucket": "s3.bucket",
    "AWS::SNS::Topic": "sns.topic", "AWS::ElasticLoadBalancingV2::LoadBalancer": "elbv2.load-balancer", "AWS::EC2::Instance": "ec2.instance",
}
# The regional services panel groups its cards by purpose, under small uppercase mono headings, in this order.
CATEGORIES = (("compute", "Compute / containers"), ("cicd", "CI/CD"), ("data", "Data / storage"), ("integration", "Integration"),
              ("security", "Security & identity"), ("observability", "Observability"), ("ai", "AI / ML"), ("network", "Network / edge"),
              ("other", "Other"))
CATEGORY_OF = {
    "ec2": "compute", "ecs": "compute", "eks": "compute", "lambda": "compute", "ecr": "compute", "autoscaling": "compute", "batch": "compute",
    "apprunner": "compute", "elasticbeanstalk": "compute", "lightsail": "compute",
    "codepipeline": "cicd", "codebuild": "cicd", "codecommit": "cicd", "codedeploy": "cicd", "codeartifact": "cicd", "codestar-connections": "cicd",
    "s3": "data", "dynamodb": "data", "rds": "data", "elasticache": "data", "efs": "data", "opensearch": "data", "redshift": "data", "glue": "data",
    "athena": "data", "kinesis": "data", "firehose": "data", "kafka": "data", "backup": "data", "memorydb": "data", "docdb": "data", "neptune": "data",
    "fsx": "data", "lakeformation": "data",
    "sns": "integration", "sqs": "integration", "events": "integration", "stepfunctions": "integration", "apigateway": "integration",
    "apigatewayv2": "integration", "mq": "integration", "scheduler": "integration", "appsync": "integration", "servicediscovery": "integration",
    "iam": "security", "secretsmanager": "security", "kms": "security", "acm": "security", "wafv2": "security", "cognito": "security",
    "guardduty": "security", "inspector": "security", "inspector2": "security", "securityhub": "security", "accessanalyzer": "security", "sso": "security",
    "cloudwatch": "observability", "logs": "observability", "xray": "observability", "ssm": "observability", "cloudtrail": "observability",
    "bedrock": "ai", "sagemaker": "ai", "comprehend": "ai", "rekognition": "ai", "textract": "ai", "kendra": "ai", "q": "ai",
    "cloudfront": "network", "route53": "network", "globalaccelerator": "network", "elbv2": "network", "elb": "network",
    "ec2.elastic-ip": "network", "ec2.transit-gateway": "network", "ec2.vpc-endpoint": "network", "ec2.nat-gateway": "network",
    "ec2.internet-gateway": "network", "ec2.vpn-gateway": "network", "ec2.vpc-peering": "network", "ec2.transit-gateway-attachment": "network",
    "ec2.customer-gateway": "network", "ec2.vpn-connection": "network", "directconnect": "network",
}
# Kinds that follow what they serve: the artifact bucket and the rule that starts a pipeline sit with CI/CD, the alarm
# topic with observability.
FLEXIBLE_CATEGORY = {"s3", "events", "sns", "sqs", "logs", "iam", "secretsmanager", "kms"}
PULLING_CATEGORIES = {"cicd", "observability", "ai"}
PANEL_MIN = 4             # a services group with fewer cards (or a single purpose) has no headings
PANEL_ALONE = 12          # ... nor one drawn without a VPC beside it (a view of its own) with fewer cards than this
PANEL_COLUMNS = 2
PANEL_GAP_X, PANEL_GAP_Y, PANEL_SECTION_GAP = 24, 16, 16




# ---------------------------------------------------------------------------
# Text measurement and wrapping (no font available at render time; widths are estimates for Ember/Helvetica metrics)
# ---------------------------------------------------------------------------
NBSP = "\u00a0"
BREAKS = "-_/"     # an over-long word may be split after one of these
MIN_PIECE = 4      # ... never leaving a piece shorter than this
RAW_ID = re.compile(r"^(?:i|igw|nat|vpce|eni|vol|sg|rtb|subnet|vpc|eipalloc|eipassoc|tgw|tgw-attach|acl|ami|snap|lt|pcx|vgw|cgw|dopt|fl)-[0-9a-f]{8,17}$")


def char_width(ch, size):
    o = ord(ch)
    if 0x1100 <= o <= 0x11FF or 0x3000 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF:
        return size * 1.0
    if ch in "iljtfr.,:;|!'’`":
        return size * 0.32
    if ch in " " + NBSP:
        return size * 0.28
    if ch.isdigit():
        return size * 0.58
    if ch.isupper():
        return size * 0.70 if ch in "MW" else size * 0.64
    if ch.islower():
        return size * 0.60 if ch in "mw" else size * 0.54
    return size * 0.5


def text_width(text, size, bold=False, mono=False, spacing=0.0):
    """Estimated width of `text` at `size` px: proportional Ember/Helvetica metrics, or a monospace advance of 0.6 em
    (wide characters take a full em) plus `spacing` per character."""
    if mono:
        return sum(size * (1.0 if char_width(c, size) == size else 0.6) + spacing for c in str(text))
    return sum(char_width(c, size) for c in text) * (1.07 if bold else 1.03) + spacing * len(text)


def split_word(word, ok):
    """The longest head of `word` that ends after - _ or /, leaves at least MIN_PIECE characters on both sides and
    passes `ok`; None when there is none."""
    best = None
    for i in range(MIN_PIECE, len(word) - MIN_PIECE + 1):
        if word[i - 1] in BREAKS and ok(word[:i]):
            best = i
    return word[:best] if best else None


def cut_word(word, fits):
    """A word with no usable separator, cut by characters (the last resort), still leaving MIN_PIECE characters."""
    cut = len(word)
    while cut > 1 and not fits(word[:cut]):
        cut -= 1
    if 0 < len(word) - cut < MIN_PIECE:
        cut = max(1, len(word) - MIN_PIECE)
    return word[:cut]


def place_long(word, current, fits):
    """(finished lines, open line) after placing a word wider than a whole line: split at - _ / (else by characters),
    its head on the current line only when that saves a line, so a long name otherwise starts on a line of its own."""
    def run(line):
        done, rest = [], word
        while rest:
            prefix = f"{line} " if line else ""
            head = split_word(rest, lambda h: fits(prefix + h))
            if head is None and line:
                done.append(line)
                line = ""
                continue
            if head is None:
                head = cut_word(rest, fits)
            rest = rest[len(head):]
            line = prefix + head
            if rest:
                done.append(line)
                line = ""
                if fits(rest):
                    line, rest = rest, ""
        return done, line
    done, line = run("")
    alone = (([current] if current else []) + done, line)
    shared = run(current) if current else alone
    return shared if len(shared[0]) < len(alone[0]) else alone


def wrap(text, size, width, max_lines, bold=False, mono=False, spacing=0.0):
    """Lines that fit `width`. Breaks at spaces first; a word wider than a whole line is split after - _ or / (only
    there, and never leaving a piece shorter than four characters); a word without such a place is cut by characters.
    A middle dot stays at the end of the line before a break, "× 4" stays together, and a last line shorter than four
    characters takes the word before it. Returns (lines, truncated)."""
    text = " ".join(str(text or "").split())
    if not text:
        return [], False

    def fits(s):
        return text_width(s, size, bold, mono, spacing) <= width
    text = re.sub(r"× (?=\d)", "×" + NBSP, text.replace(" · ", NBSP + "· "))
    lines, current = [], ""
    for word in text.split(" "):
        trial = f"{current} {word}" if current else word
        if fits(trial):
            current = trial
        elif fits(word):
            lines.append(current)
            current = word
        else:
            done, current = place_long(word, current, fits)
            lines += done
    if current:
        lines.append(current)
    if len(lines) >= 2 and len(lines[-1].replace(NBSP, " ").strip()) < MIN_PIECE and " " in lines[-2]:
        head, moved = lines[-2].rsplit(" ", 1)
        if fits(f"{moved} {lines[-1]}"):
            lines[-2:] = [head, f"{moved} {lines[-1]}"]
    lines = [line.replace(NBSP, " ") for line in lines]
    truncated = len(lines) > max_lines
    if truncated:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(last + "…", size, bold, mono, spacing) > width:
            last = last[:-1]
        lines[-1] = last.rstrip(" ·-_/,") + "…"
    return lines, truncated


def short_id(native):
    """An AWS resource id shortened for a drawing: the prefix, the first and last four hex digits (sg-0313…8235)."""
    m = re.match(r"^([a-z]+(?:-[a-z]+)*)-([0-9a-f]{8,17})$", str(native or ""))
    return f"{m.group(1)}-{m.group(2)[:4]}…{m.group(2)[-4:]}" if m and len(m.group(2)) > 8 else str(native or "")


def detail_ids(text):
    """The raw resource ids visible_detail() takes out of a detail line, shortened, for the node's id line."""
    return [short_id(p.strip()) for p in str(text or "").split(" · ") if RAW_ID.match(p.strip())]


def visible_detail(text, label=""):
    """The detail line without raw resource ids (i-0f7..., nat-08a...) and, under a label that already counts the
    resources ("Security groups × 11"), without the word "Aggregated". Both stay in the node's <title>."""
    parts = [p for p in str(text or "").split(" · ") if p.strip() and not RAW_ID.match(p.strip())]
    if "×" in str(label) and parts and parts[0].strip().lower() == "aggregated":
        parts = parts[1:]
    return " · ".join(parts)


def fit_line(text, size, width, bold=False, mono=False, spacing=0.0):
    """`text` on one line, shortened with "…" when it is wider than `width`."""
    lines, _ = wrap(text, size, width, 1, bold, mono, spacing)
    return lines[0] if lines else ""


# Connector labels are short uppercase mono tags ("5432", "DB SECRET", "TARGET"); the full label stays in the
# connector's <title>. These relationship names of the inventory have a shorter tag.
SHORT_LABELS = {"registered target": "target", "associated with": "assoc.", "member of": "member", "cluster member": "member",
                "attached to": "attached", "routes to": "route", "configured target": "target", "dead-letter queue": "DLQ",
                "deploys to": "deploy", "writes to": "writes", "reads from": "reads", "publishes to": "publish", "subscribes to": "subscribe",
                "logs to": "logs", "forwards to": "forward", "database endpoint": "DB endpoint", "shared secret": "secret",
                "security group attachment": "SG"}
FILLER = {"to", "of", "with", "from", "the", "a", "an", "via"}
EDGE_TAG_MAX = 30   # characters of a connector tag; longer ones are shortened at a word with "…"


def edge_tag(label):
    """The short uppercase tag drawn on a connector for its label."""
    text = " ".join(str(label or "").split())
    if not text:
        return ""
    text = SHORT_LABELS.get(text.lower(), text)
    words = text.split(" ")
    while len(words) > 1 and words[-1].lower() in FILLER:
        words.pop()
    while len(words) > 1 and words[0].lower() in FILLER:
        words.pop(0)
    text = " ".join(words).upper()
    if len(text) <= EDGE_TAG_MAX:
        return text
    head = text[:EDGE_TAG_MAX - 1]
    if " " in head[EDGE_TAG_MAX // 2:]:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ·-_/,:") + "…"


# ---------------------------------------------------------------------------
# Icons from the aws-diagram-design companion skill
# ---------------------------------------------------------------------------
def icon_roots(explicit=None):
    """Where the official icons are: an explicit --icons folder (used as given, no fallback), $MODA_AWS_ICONS, the
    aws-diagram-design skill beside this one, or the client's skills folders under the project and the home directory."""
    here = Path(__file__).resolve()
    if explicit is not None:
        return [explicit] if (explicit / "INDEX.md").is_file() else []
    candidates = []
    env = __import__("os").environ.get("MODA_AWS_ICONS")
    if env:
        candidates.append(Path(env))
    candidates.append(here.parents[2] / "aws-diagram-design" / "assets" / "aws-icons")  # skills root sibling
    for base in (Path.cwd(), Path.home()):
        for client in (".kiro", ".claude", ".agents"):
            candidates.append(base / client / "skills" / "aws-diagram-design" / "assets" / "aws-icons")
    return [c for c in candidates if c and (c / "INDEX.md").is_file()]


class IconSet:
    def __init__(self, root):
        self.root = root
        self.cache = {}

    def inner(self, relative):
        """The icon's drawing as a group scaled to 1 px per viewBox unit, or None. The file's outer <svg>, <title> and ids
        are dropped (two icons of one category share a background id)."""
        if self.root is None:
            return None
        if relative in self.cache:
            return self.cache[relative]
        path = self.root / relative
        result = None
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            box = re.search(r'viewBox="([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)"', text)
            body = re.sub(r"^.*?<svg[^>]*>", "", text, count=1, flags=re.S)
            body = re.sub(r"</svg>\s*$", "", body, flags=re.S)
            body = re.sub(r"<title>.*?</title>", "", body, flags=re.S)
            body = re.sub(r"<\?xml[^>]*\?>|<!--.*?-->", "", body, flags=re.S)
            body = re.sub(r'\sid="[^"]*"', "", body)
            if box and "<script" not in body.lower():
                result = (body.strip(), float(box.group(3)), float(box.group(4)))
        self.cache[relative] = result
        return result


def node_type(node):
    kind = node.get("type") or ""
    return CFN_TO_TYPE.get(kind, kind)


def icon_for(node):
    kind = node_type(node)
    if kind in ICONS:
        return ICONS[kind]
    prefix = kind.split(".")[0].split("::")[0].lower()
    if prefix in ICONS:
        return ICONS[prefix]
    service = str(node.get("service") or prefix or "aws").lower()
    if service in ICONS:
        return ICONS[service]
    return (None, SOFT, service[:6].upper() or "AWS")


# ---------------------------------------------------------------------------
# Layout: the arrangement an architect draws by hand
# ---------------------------------------------------------------------------
# Region: VPCs side by side, then the regional-services group, then the other groups and loose nodes, in rows. VPC: the
# gateways on top, Availability Zones as columns of one width (subnets stacked in tiers aligned across the columns,
# public first), then one band per subnet span (resources deployed in several subnets), then the VPC-level nodes in a
# row. Other groups: a grid. Sizes are computed bottom-up, positions top-down, every value on the GRID; then arrange()
# picks each group's column count and member order and slides rows under what they connect to (align_rows).
def esc(value):
    return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


ARN = re.compile(r"\barn:aws[a-z-]*:[^\s]+")


def display_label(text):
    """A node name as drawn: an ARN in it shortened to its resource name (the full name stays in the <title>)."""
    return ARN.sub(lambda m: re.split(r"[:/]", m.group(0))[-1] or m.group(0), str(text or ""))


def node_lines(node, width=TEXT_W):
    label, t1 = wrap(display_label(node.get("label", "")), LABEL_SIZE, width, MAX_LABEL_LINES, True)
    lines = min(4, max(1, int(node.get("detail_lines") or MAX_DETAIL_LINES)))  # a network overview card asks for three
    detail, t2 = wrap(visible_detail(node.get("detail", ""), node.get("label", "")), NODE_DETAIL_SIZE, width, lines, mono=True)
    return label, detail, t1 or t2


def id_line(node, width=TEXT_W):
    """The node's resource id, shortened, in mono under its text (only when the detail line carried a raw id)."""
    ids = detail_ids(node.get("detail", ""))
    return fit_line(", ".join(ids), ID_SIZE, width, mono=True) if ids else ""


def is_external(node):
    """A component outside the assessed scope (a managed service the workload calls, the internet, its users)."""
    return bool(node.get("external")) or node_type(node).startswith("external.") or node_type(node) in {"internet", "users", "client"}


BADGE_ROW = 16     # a row of route-table chips under the card text
LINK_ROW = 24      # one chip per connector to a component of another view
GAP = 32           # between siblings, vertically: a corridor for two or three connectors and their tags
GAP_X = 48         # between siblings, horizontally: room for an arrow and a short tag between two cards
FLOW_GAP_X = 96    # ... in a group whose members are a chain of labelled connectors (a pipeline): room for the tags
# The report's content column is PAGE_W wide (report_kit.py: .wrap), and every view is drawn PAGE_W wide so it shows
# at 1:1 there: 12 px names stay 12 px. 1,200 px fits every common desktop browser window (1,280 px and up: 1920x1080
# at 150 % scaling, 1366x768, 1440x900, 1536x864) without a horizontal scroll bar. The layout wraps rows and picks
# column counts to keep a drawing within FIT_W.
PAGE_W = 1200
FIT_W = PAGE_W - 2 * 24   # PAGE_W less the margins (MARGIN)
MAX_ROW_W = FIT_W  # a row of groups wraps beyond this width
PAD = 16           # inside a group, left/right/bottom
HEAD = 32          # inside a group, top: the title band (24) and a free row a connector can turn in before it leaves the group
EMPTY_H = 40       # a subnet with nothing in it: a short band with its title
WRAP_PAD = 8       # inside a security group frame, target group or Auto Scaling group container
WRAP_HEAD = 24     # its title band: name and short id on one line (40 when they need two)
CATEGORY_HEAD = 24 # a purpose heading of the regional services panel
STRETCH = 0.6      # groups side by side get the row's height when they are at least this share of it
_SIZES = {}


def snap(value, step=GRID):
    return int(math.ceil(value / step - 1e-9)) * step


def card_height(node, badges=0):
    label, detail, _ = node_lines(node)
    text_h = len(label) * LABEL_LH + (2 + len(detail) * NODE_DETAIL_LH if detail else 0) + (ID_LH if id_line(node) else 0) + (BADGE_ROW if badges else 0)
    return snap(max(ICON + 2 * CARD_PAD, CARD_PAD + text_h + 6))


def spof_caption(node, width=NODE_W):
    return wrap(node.get("spof") or "", CAPTION_SIZE, width, 2)[0] if node.get("spof") else []


def node_parts(node, badges=0, links=0):
    """(box width, box height, card (dx, dy, w, h) inside the box, caption lines). The box is the card, the dashed red
    ring and its caption for a single point of failure, and one chip row per connector to another view."""
    key = (node.get("label"), node.get("detail"), node.get("detail_lines"), node.get("spof"), badges, links)
    if key not in _SIZES:
        m = SPOF_PAD if node.get("spof") else 0
        ch = card_height(node, badges)
        caption = spof_caption(node, NODE_W + 2 * m)
        h = ch + 2 * m + (len(caption) * CAPTION_LH + 4 if caption else 0) + LINK_ROW * links
        _SIZES[key] = (NODE_W + 2 * m, snap(h), (m, m, NODE_W, ch), caption)
    return _SIZES[key]


def node_size(node, badges=0, links=0):
    w, h, _, _ = node_parts(node, badges, links)
    return (w, h)


def card_box(node, box, badges=0, links=0):
    """The card inside a node's box (without the ring, caption and chips)."""
    _, _, (dx, dy, w, h), _ = node_parts(node, badges, links)
    return (box[0] + dx, box[1] + dy, w, h)


def icon_box(box, margin=0):
    """The icon inside a node's card: top left."""
    x, y, w, h = box
    return (x + margin + CARD_PAD, y + margin + CARD_PAD, ICON, ICON)


def node_counts(graph, badge_ids):
    """{node id: (route-table chips, chips to other views)}: what a card's size depends on besides its text."""
    badges = {}
    for e in graph["edges"]:
        if e["id"] in badge_ids:
            badges[e["source"]] = badges.get(e["source"], 0) + 1
    links = graph.get("links", {})
    return {n["id"]: (badges.get(n["id"], 0), len(links.get(n["id"], []))) for n in graph["nodes"]}


def card_boxes(graph, boxes, badge_ids):
    counts = node_counts(graph, badge_ids)
    return {n["id"]: card_box(n, boxes[n["id"]], *counts[n["id"]]) for n in graph["nodes"] if n["id"] in boxes}


def is_badge_edge(edge, nodes):
    target = nodes.get(edge["target"]) or {}
    hint = str(edge.get("drawn_as") or "").lower()
    return "badge" in hint or target.get("type") in BADGE_TARGETS


def subnet_order(group, index=0):
    """Public subnets first, then by address (app subnets usually come before database subnets), so the order does not
    depend on the language of the labels; without an address, the graph's own order decides."""
    import ipaddress
    found = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3}/\d{1,2})\b", str(group.get("label", "")))
    try:
        net = int(ipaddress.ip_network(found.group(1), strict=False).network_address) if found else 1 << 40
    except ValueError:
        net = 1 << 40
    return (0 if is_public_subnet(group) else 1, net, index)


def grid(items, columns, gap_x=GAP_X, gap_y=GAP):
    """Place (id, w, h) items in rows of `columns`; returns ({id: (x, y)}, width, height, [[ids] per row])."""
    pos, lines, x, y, row_h, width = {}, [], 0, 0, 0, 0
    for i, (iid, w, h) in enumerate(items):
        if i and i % columns == 0:
            x, y, row_h = 0, y + row_h + gap_y, 0
        if x == 0:
            lines.append([])
        lines[-1].append(iid)
        pos[iid] = (x, y)
        x += w + gap_x
        row_h = max(row_h, h)
        width = max(width, x - gap_x)
    return pos, width, (y + row_h) if items else 0, lines


def rows(items, max_width=MAX_ROW_W):
    """Place (id, w, h) items left to right, starting a new row when the next one would pass `max_width`."""
    pos, lines, x, y, row_h, width = {}, [], 0, 0, 0, 0
    for iid, w, h in items:
        if x and x + w > max_width:
            x, y, row_h = 0, y + row_h + GAP, 0
        if x == 0:
            lines.append([])
        lines[-1].append(iid)
        pos[iid] = (x, y)
        x += w + GAP_X
        row_h = max(row_h, h)
        width = max(width, x - GAP_X)
    return pos, width, (y + row_h) if items else 0, lines


def columns_for(n, kind):
    if kind == "az":
        return 1
    if kind == "category":
        return PANEL_COLUMNS
    if kind == "subnet":
        return min(n, 2) if n <= 4 else 3
    if kind == "subnet-span":
        return min(n, 4) or 1
    if n <= 4:
        return max(1, n)
    return min(5, -(-n // 2)) if n <= 10 else 5


FIXED_COLUMNS = {"az", "region", "category"}   # the arrangement search leaves these column counts alone


def column_options(n, kind, width=MAX_ROW_W):
    """Column counts worth trying for a grid of n items in a group whose content may be `width` wide."""
    if n < 2 or kind in FIXED_COLUMNS:
        return []
    fit = max(1, (width + GAP_X) // (NODE_W + GAP_X))
    out = {1, 2, 3, -(-n // 2), -(-n // 3), columns_for(n, kind), min(n, fit)}
    return sorted(c for c in out if 1 <= c <= min(n, fit))


GATEWAYS = {"ec2.internet-gateway", "ec2.vpn-gateway", "ec2.egress-only-internet-gateway", "ec2.transit-gateway-attachment"}
# VPC-wide plumbing drawn in the top row of the VPC, next to the gateways: endpoints and the aggregates every subnet uses.
VPC_TOP = {"ec2.vpc-endpoint", "ec2.route-table", "ec2.security-group", "ec2.flow-log", "ec2.network-acl", "ec2.dhcp-options"}


def flow_order(ids, edges):
    """Members of one group in the order their connectors run (a chain of sources and targets kept next to each other),
    so the grid puts connected components side by side instead of in graph order. Unconnected members follow."""
    inside = set(ids)
    out, incoming = {}, {i: 0 for i in ids}
    for e in edges:
        if e["source"] in inside and e["target"] in inside and e["source"] != e["target"]:
            out.setdefault(e["source"], []).append(e["target"]); incoming[e["target"]] += 1
    linked = {i for i in ids if out.get(i) or incoming[i]}
    order, seen = [], set()

    def visit(i):
        if i in seen:
            return
        seen.add(i); order.append(i)
        for j in out.get(i, []):
            visit(j)
    for i in [i for i in ids if i in linked and not incoming[i]] + [i for i in ids if i in linked]:
        visit(i)
    return order + [i for i in ids if i not in seen]


class Layout:
    """Boxes of every group and node. `cols` overrides a group's column count, `order` the order of its members (nodes
    and the frames around them); arrange() searches both."""

    def __init__(self, graph, cols=None, order=None):
        self.graph = graph
        self.groups = {g["id"]: g for g in graph.get("groups", [])}
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        self.cols, self.order = cols or {}, order or {}
        self.children = {gid: [] for gid in self.groups}      # child group ids
        self.members = {gid: [] for gid in self.groups}       # node ids directly in the group
        self.roots = []
        for gid, g in self.groups.items():
            (self.children[g["parent"]] if g.get("parent") in self.groups else self.roots).append(gid)
        self.loose = []
        for n in graph["nodes"]:
            (self.members[n["group"]] if n.get("group") in self.groups else self.loose).append(n["id"])
        refs = {**graph.get("refs", {}), **self.nodes}
        self.badges = {}
        for e in graph["edges"]:
            if is_badge_edge(e, refs):
                self.badges[e["source"]] = self.badges.get(e["source"], 0) + 1
        self.links = {nid: len(v) for nid, v in graph.get("links", {}).items()}
        self.size, self.rel, self.boxes = {}, {}, {}
        self.title_lines = {}  # group id -> lines of its title (1 or 2)
        self.lines = {}        # group id -> rows of movable units (nodes, frames) that align_rows may slide
        self.units = {}        # group id -> its movable units in drawing order
        self.used_cols = {}    # group id -> columns of its grid
        self.band_y = {}       # span id -> its top inside the subnets it is drawn in
        self.gap_x = {}        # group id -> horizontal gap of its grid
        self.panel_cols = {}   # services panel id -> card columns of its purpose sections (PANEL_COLUMNS unless it has a row to itself)
        self.avail = {}        # group id -> the widest its box may be for the drawing to fit FIT_W
        def walk(gid, width):
            self.avail[gid] = width
            for c in self.children[gid]:
                walk(c, width - 2 * self.pad(gid))
        for gid in self.roots:
            walk(gid, FIT_W)
        self.overlays = self.find_overlays()

    def kind(self, gid):
        return self.groups[gid].get("kind") or "other"

    def is_wrap(self, gid):
        return gid in self.groups and self.kind(gid) in WRAP_KINDS

    def movable(self, iid):
        return iid in self.nodes or self.is_wrap(iid)

    def inner(self, gid):
        """The widest the content of a group may be."""
        return max(NODE_W, self.avail.get(gid, FIT_W) - 2 * self.pad(gid))

    def fit_cols(self, gid, gap=GAP_X):
        """How many cards fit side by side in the group's content width."""
        return max(1, (self.inner(gid) + gap) // (NODE_W + gap))

    def panel_columns(self, gid):
        """Card columns of a purpose section of the services panel `gid`'s parent."""
        return self.panel_cols.get(self.groups[gid].get("parent"), PANEL_COLUMNS)

    def pad(self, gid):
        return 0 if self.kind(gid) == "category" else WRAP_PAD if self.is_wrap(gid) else PAD

    def head(self, gid):
        if self.is_wrap(gid):
            return WRAP_HEAD + 16 * (self.title_lines.get(gid, 1) - 1)
        if self.kind(gid) == "category":
            return CATEGORY_HEAD
        return HEAD + TITLE_LH * (self.title_lines.get(gid, 1) - 1)

    def is_empty(self, gid):
        return not self.children[gid] and not self.members[gid]

    def is_flow(self, gid, units):
        """True when the group's members are joined by labelled connectors, at least one per two members."""
        labelled = 0
        for e in self.graph["edges"]:
            a, b = self.unit_in(gid, e["source"]), self.unit_in(gid, e["target"])
            labelled += bool(a and b and a != b and str(e.get("label") or "").strip())
        return len(units) >= 3 and labelled >= max(2, len(units) // 2)

    def contents(self, iid):
        """The item and everything inside it."""
        out = [iid]
        if iid in self.groups:
            for c in self.children[iid]:
                out += self.contents(c)
            out += self.members[iid]
        return out

    def unit_in(self, gid, item):
        """The direct member of `gid` (node or child group) that holds `item`, or None."""
        while item is not None:
            parent = self.nodes[item].get("group") if item in self.nodes else self.groups[item].get("parent") if item in self.groups else None
            if parent == gid:
                return item
            item = parent if parent in self.groups else None
        return None

    def unit_order(self, gid):
        units = [c for c in self.children[gid] if self.is_wrap(c)] + self.members[gid]
        if gid in self.order and sorted(self.order[gid]) == sorted(units):
            return list(self.order[gid])
        edges = []
        for e in self.graph["edges"]:
            a, b = self.unit_in(gid, e["source"]), self.unit_in(gid, e["target"])
            if a and b and a != b:
                edges.append({"source": a, "target": b})
        return flow_order(units, edges)

    def measure_node(self, nid):
        self.size[nid] = node_size(self.nodes[nid], self.badges.get(nid, 0), self.links.get(nid, 0))
        return self.size[nid]

    def stretch(self, lines):
        """Groups side by side in a row get the row's height, so a row of zones reads as one band."""
        for line in lines:
            groups = [i for i in line if i in self.groups and not self.is_wrap(i)]
            if len(line) > 1 and groups:
                top = max(self.size[i][1] for i in line)
                lanes = len(groups) == len(line) and len({self.kind(i) for i in groups}) == 1 and not any(self.children[i] for i in groups)
                for i in groups:
                    if lanes or self.size[i][1] >= STRETCH * top:  # a much shorter zone stays short rather than half empty; lanes line up
                        self.size[i] = (self.size[i][0], top)

    def measure_group(self, gid):
        g = self.groups[gid]
        kind = self.kind(gid)
        for cid in self.children[gid]:
            self.measure_group(cid)
        for nid in self.members[gid]:
            self.measure_node(nid)
        wrapped = self.is_wrap(gid)
        categories = [c for c in self.children[gid] if self.kind(c) == "category"]
        if kind == "vpc":
            w, h = self.arrange_vpc(gid)
        elif kind == "region":
            w, h = self.arrange_region(gid)
        elif kind == "category":
            units = self.unit_order(gid)
            panel = self.panel_columns(gid)
            cols = max(1, min(len(units), panel))
            pos, w, h, lines = grid([(i, *self.size[i]) for i in units], cols, PANEL_GAP_X, PANEL_GAP_Y)
            self.rel.update(pos)
            self.units[gid], self.used_cols[gid] = units, cols
            self.lines[gid] = []  # a panel section reads as a list: its cards stay left-aligned
            self.size[gid] = (snap(max(w, panel * NODE_W + (panel - 1) * PANEL_GAP_X if len(units) > 1 else w)), snap(h + CATEGORY_HEAD))
            return self.size[gid]
        elif categories:  # the regional services panel: its purposes stacked, each a headed grid
            fixed = categories + [c for c in self.children[gid] if c not in categories and not self.is_wrap(c)]
            units = self.unit_order(gid)
            pos, w, h, lines = grid([(i, *self.size[i]) for i in fixed + units], 1, PANEL_GAP_X, PANEL_SECTION_GAP)
            self.rel.update(pos)
            self.units[gid], self.used_cols[gid] = units, 1
            self.lines[gid] = []
        elif kind == "subnet" and self.is_empty(gid):
            w, h = 0, 0
        else:
            fixed = [c for c in self.children[gid] if not self.is_wrap(c)]
            if kind == "az":
                order = list(self.groups)
                fixed.sort(key=lambda c: subnet_order(self.groups[c], order.index(c)))
            units = self.unit_order(gid)
            items = fixed + units
            self.gap_x[gid] = FLOW_GAP_X if self.is_flow(gid, units) else GAP_X
            cols = 1 if kind == "az" else max(1, self.cols.get(gid) or min(columns_for(len(items), kind), self.fit_cols(gid, self.gap_x[gid])))
            pos, w, h, lines = grid([(i, *self.size[i]) for i in items], cols, self.gap_x[gid])
            self.rel.update(pos)
            self.stretch(lines)
            self.units[gid], self.used_cols[gid] = units, cols
            self.lines[gid] = [line for line in lines if all(self.movable(i) for i in line)]
        if wrapped:  # name and short id on one line when they fit, else two
            self.title_lines[gid] = wrap_title_lines(g, snap(w + 2 * WRAP_PAD))
        else:  # a long title takes two lines rather than widening the group far beyond its content (a frame's is shortened)
            need = text_width(str(g.get("label", "")), GROUP_LABEL_SIZE, True) + 44
            w = max(w, 120, need if need <= max(w, TITLE_MIN_W) else max(TITLE_MIN_W, need / 2 + 40))
            self.title_lines[gid] = len(group_title(g, snap(w + 2 * PAD))[0])
        if kind == "subnet" and self.is_empty(gid):
            self.size[gid] = (snap(w + 2 * PAD), EMPTY_H + TITLE_LH * (self.title_lines[gid] - 1))
            return self.size[gid]
        self.size[gid] = (snap(w + 2 * self.pad(gid)), snap(h + self.head(gid) + self.pad(gid)))
        return self.size[gid]

    def arrange_region(self, gid):
        """The regional services panel on the left and the VPCs beside it, in one row, when they fit the region's width;
        else the VPCs in rows and the panel under them. A panel with a row to itself takes as many card columns as fit.
        Other groups and loose nodes in rows below."""
        kids = self.children[gid]
        vpcs = [c for c in kids if self.kind(c) == "vpc"]
        services = [c for c in kids if self.kind(c) == "services"]
        rest = [c for c in kids if c not in vpcs and c not in services and not self.is_wrap(c)]
        units = self.unit_order(gid)
        inner = self.inner(gid)
        top = services + vpcs
        beside = sum(self.size[c][0] + GAP_X for c in top) - GAP_X <= inner
        if not beside:
            top = vpcs + services
        if not beside or not vpcs:
            for svc in services:
                fit = (self.inner(svc) + PANEL_GAP_X) // (NODE_W + PANEL_GAP_X)
                if fit > PANEL_COLUMNS and svc not in self.panel_cols:
                    self.panel_cols[svc] = fit
                    self.measure_group(svc)
        pos, width, y, lines = {}, 0, 0, []
        if top:
            tpos, width, top_h, lines = rows([(c, *self.size[c]) for c in top], inner)
            pos.update(tpos)
            self.stretch(lines)
            y = max(pos[c][1] + self.size[c][1] for c in top) + GAP
        below = [(i, *self.size[i]) for i in rest + units]
        if below:
            bpos, bw, bh, blines = rows(below, max([inner, width] + [i[1] for i in below]))
            pos.update({k: (px, py + y) for k, (px, py) in bpos.items()})
            self.stretch(blines)
            lines += blines
            width, y = max(width, bw), y + bh + GAP
        self.rel.update(pos)
        self.units[gid], self.used_cols[gid] = units, max([len(line) for line in lines] or [1])
        self.lines[gid] = [line for line in lines if all(self.movable(i) for i in line)]
        return width, max(y - GAP, 0)

    def tiers(self, az):
        """[(tier key, subnet id)] of an AZ column that holds subnets only: public subnets first, then private, each
        ranked by address (then graph order, not the label's language); None for any other AZ."""
        subs = self.children[az]
        if self.members[az] or not subs or any(self.kind(s) != "subnet" for s in subs):
            return None
        order = list(self.groups)
        ranked = sorted(subs, key=lambda s: subnet_order(self.groups[s], order.index(s)))
        public = [s for s in ranked if is_public_subnet(self.groups[s])]
        private = [s for s in ranked if not is_public_subnet(self.groups[s])]
        return [((0, i), s) for i, s in enumerate(public)] + [((1, i), s) for i, s in enumerate(private)]

    def sorted_azs(self, vpc):
        return sorted([c for c in self.children[vpc] if self.kind(c) == "az"], key=lambda c: str(self.groups[c].get("az") or self.groups[c].get("label")))

    def find_overlays(self):
        """{span id: (tier key, [AZ ids], [subnet ids])} for the bands of resources deployed in several subnets that are
        drawn inside those subnets, across their AZ columns (as in the official diagrams): the band's subnets are one
        tier of two or more neighbouring AZ columns, one subnet per column. Any other span stays a band under the AZ
        columns."""
        out = {}
        for sid, g in self.groups.items():
            parent = g.get("parent")
            if self.kind(sid) != "subnet-span" or parent not in self.groups or self.kind(parent) != "vpc":
                continue
            covered = list(dict.fromkeys(g.get("subnet_ids") or []))
            if len(covered) < 2 or any(c not in self.groups or self.kind(c) != "subnet" for c in covered):
                continue
            azs = self.sorted_azs(parent)
            columns = {az: self.tiers(az) for az in azs}
            if len(azs) < 2 or any(col is None for col in columns.values()):
                continue
            where = {s: (az, key) for az, col in columns.items() for key, s in col}
            if any(c not in where for c in covered):
                continue
            keys = {where[c][1] for c in covered}
            idx = sorted(azs.index(where[c][0]) for c in covered)
            if len(keys) != 1 or len(set(idx)) != len(idx) or idx != list(range(idx[0], idx[0] + len(idx))):
                continue
            out[sid] = (keys.pop(), [azs[i] for i in idx], covered)
        return out

    def equalize_azs(self, azs):
        """Subnets of one tier sit at the same height in every AZ column (public tiers first, then private, matched by
        position), and every AZ column has one width. A subnet with nothing in it stays a short band with its title. A
        tier that holds a band of resources deployed across its subnets makes room for it under the subnets' own
        components, and the columns widen until the band fits."""
        columns = {}
        for az in azs:
            col = self.tiers(az)
            if col is None:
                return
            columns[az] = col
        if len(columns) < 2:
            return
        overlays = {sid: ov for sid, ov in self.overlays.items() if set(ov[1]) <= set(azs)}
        by_tier = {}
        for sid, (key, _, _) in overlays.items():
            by_tier.setdefault(key, []).append(sid)
        banded = {c for ov in overlays.values() for c in ov[2]}
        keys = sorted({k for col in columns.values() for k, _ in col})
        inner = max([self.size[s][0] for col in columns.values() for _, s in col] + [self.size[az][0] - 2 * PAD for az in azs])
        for sid, (_, cov, _) in overlays.items():
            m = len(cov)
            inner = max(inner, snap((self.size[sid][0] + 2 * PAD - (m - 1) * (2 * PAD + GAP_X)) / m))
        tier_h = {}
        for k in keys:
            in_tier = [s for col in columns.values() for kk, s in col if kk == k]
            if k in by_tier:
                y_band = max([self.size[s][1] - PAD for s in in_tier if not self.is_empty(s)] or [HEAD - GAP]) + GAP
                for sid in by_tier[k]:
                    self.band_y[sid] = y_band
                    y_band += self.size[sid][1] + GAP
                tier_h[k] = snap(y_band - GAP + PAD)
            else:
                tier_h[k] = max([self.size[s][1] for s in in_tier if not self.is_empty(s)] or [self.size[s][1] for s in in_tier])
        for az in azs:
            have, y = dict(columns[az]), 0
            for k in keys:
                if k in have:
                    s = have[k]
                    self.rel[s] = (0, y)
                    self.size[s] = (inner, self.size[s][1] if self.is_empty(s) and s not in banded else tier_h[k])
                y += tier_h[k] + GAP
            self.size[az] = (inner + 2 * PAD, snap(y - GAP + HEAD + PAD))

    def place_bands(self):
        """Position and width of each band inside its subnets, once the AZ columns have their final place and width."""
        for sid, (key, cov, subs) in self.overlays.items():
            if sid not in self.band_y or any(az not in self.rel for az in cov):
                continue
            first = next(s for k, s in self.tiers(cov[0]) if k == key)
            last = next(s for k, s in self.tiers(cov[-1]) if k == key)
            ax, ay = self.rel[cov[0]]
            left = ax + PAD + self.rel[first][0] + PAD
            right = self.rel[cov[-1]][0] + PAD + self.rel[last][0] + self.size[last][0] - PAD
            self.rel[sid] = (left, ay + self.head(cov[0]) + self.rel[first][1] + self.band_y[sid])
            self.size[sid] = (right - left, self.size[sid][1])

    def arrange_vpc(self, gid):
        kids = self.children[gid]
        azs = self.sorted_azs(gid)
        spans = [c for c in kids if self.kind(c) == "subnet-span"]
        others = [c for c in kids if c not in azs and c not in spans and not self.is_wrap(c)]
        units = self.unit_order(gid)
        gates = [u for u in units if u in self.nodes and node_type(self.nodes[u]) in GATEWAYS | VPC_TOP]
        rest = [u for u in units if u not in gates]
        self.equalize_azs(azs)
        y, width, lines = 0, 0, []
        banded = any(set(ov[1]) & set(azs) for ov in self.overlays.values())
        row_w = max(self.inner(gid), sum(self.size[c][0] + GAP_X for c in azs) - GAP_X) if banded else self.inner(gid)
        if gates:  # the gateways, endpoints and VPC-wide aggregates sit on top, next to the public subnets, as in the official diagrams
            pos, gw, gh, gl = rows([(nid, *self.size[nid]) for nid in gates], row_w)
            self.rel.update(pos); y = gh + GAP; width = gw; lines += gl
        top = azs + others
        top_lines = []
        if top:
            # the AZ columns sit side by side, in rows of as many as fit (a band across AZ columns keeps them in one row)
            pos, tw, th, top_lines = rows([(c, *self.size[c]) for c in top], row_w)
            self.rel.update({k: (x, py + y) for k, (x, py) in pos.items()})
            self.stretch(top_lines)
            th = max(self.size[c][1] + self.rel[c][1] - y for c in top)
            y += th + GAP; width = max(width, tw)
        for cid in [c for c in spans if c not in self.band_y]:
            cw, ch = self.size[cid]
            self.rel[cid] = (0, y); y += ch + GAP; width = max(width, cw)
        cols = 1
        if rest:
            items = [(nid, *self.size[nid]) for nid in rest]
            cols = self.cols.get(gid) or (max(1, min(len(items), (max(width, NODE_W) + GAP_X) // (NODE_W + GAP_X))) if width else min(columns_for(len(items), "other"), self.fit_cols(gid)))
            pos, pw, ph, rl = grid(items, cols)
            for nid, (px, py) in pos.items():
                self.rel[nid] = (px, py + y)
            width = max(width, pw); y += ph + GAP; lines += rl
        width = snap(width)
        # span bands under the AZ columns run across the whole VPC; AZ columns widen to fill it
        for cid in [c for c in spans if c not in self.band_y]:
            self.size[cid] = (width, self.size[cid][1])
        if azs and not others and len(top_lines) == 1:
            row_w = sum(self.size[c][0] for c in azs) + GAP_X * (len(azs) - 1)
            add = (width - row_w) // len(azs) // GRID * GRID
            if add > 0:
                x = 0
                for az in azs:
                    w, h = self.size[az]
                    self.size[az] = (w + add, h); self.rel[az] = (x, self.rel[az][1]); x += w + add + GAP_X
                    for s in self.children[az]:
                        self.size[s] = (w + add - 2 * PAD, self.size[s][1])
        self.place_bands()
        self.units[gid], self.used_cols[gid] = units, cols
        self.lines[gid] = [line for line in lines if all(self.movable(i) for i in line)]
        return width, max(y - GAP, 0)

    def place(self, iid, ox, oy):
        x, y = self.rel.get(iid, (0, 0))
        w, h = self.size[iid]
        ax, ay = ox + x, oy + y
        self.boxes[iid] = (ax, ay, w, h)
        if iid in self.groups:
            pad, head = self.pad(iid), self.head(iid)
            for cid in self.children[iid]:
                self.place(cid, ax + pad, ay + head)
            for nid in self.members[iid]:
                self.place(nid, ax + pad, ay + head)

    def run(self):
        for gid in self.roots:
            self.measure_group(gid)
        for nid in self.loose:
            self.measure_node(nid)
        items = [(gid, *self.size[gid]) for gid in self.roots] + [(nid, *self.size[nid]) for nid in self.loose]
        if self.roots:
            pos, w, h, _ = rows(items, max(FIT_W, max([i[1] for i in items] or [0])))
        else:
            pos, w, h, _ = grid(items, columns_for(len(items), "other"))
        self.rel.update(pos)
        for iid in [i for i, _, _ in items]:
            self.place(iid, 0, 0)
        return self.boxes

    def shift(self, boxes, iid, dx):
        for i in self.contents(iid):
            x, y, w, h = boxes[i]
            boxes[i] = (x + dx, y, w, h)


# ---------------------------------------------------------------------------
# Grouping resources drawn around what they apply to
# ---------------------------------------------------------------------------
WRAPPER_TYPES = {"elbv2.target-group": "target-group", "autoscaling.group": "autoscaling", "eks.nodegroup": "autoscaling",
                 "ec2.security-group": "security-group"}


def member_lines(grouping, ids, kind, say):
    """(title, mono detail) of a frame or container for the grouping resources `ids` (from the graph's `members`):
    the name and the short id or port, so a reader can find the resource in the console."""
    members = {m["id"]: m for m in (grouping or {}).get("members") or []}
    found = [members[i] for i in ids if i in members]
    if not found:
        return None
    if len(found) == 1:
        m = found[0]
        ref = m.get("detail") if kind == "target-group" else short_id(m.get("native_id"))
        return m["name"], ref or ""
    return ", ".join(m["name"] for m in found), ", ".join(short_id(m.get("native_id")) if kind != "target-group" else (m.get("detail") or "") for m in found)


def wrap_groups(graph, say=lambda text: text):
    """The view graph with grouping resources turned into containers. A target group (or Auto Scaling group, or node
    group) whose members all sit in one zone becomes a dashed container around them inside that zone: the container
    carries the resource's node id, connectors to the resource end at its border, and the membership edges are drawn by
    the containment (their ids are on the container). An aggregate of target groups whose members each belong to one
    target group becomes one container per target group, named with its name and port; a connector to the aggregate
    goes to each target group it concerns (the extra lines repeat the edge id as data-edge-repeat). A security group
    attachment becomes a red dashed frame around the attached component, titled with the group's name and short id,
    carrying the attachment edge's id; the security group node itself stays where it is. Anything that cannot be drawn
    this way keeps the plain drawing."""
    nodes = {n["id"]: dict(n) for n in graph["nodes"]}
    known = {**graph.get("refs", {}), **nodes}
    groups = [dict(g) for g in graph.get("groups", [])]
    parent_of = {g["id"]: g.get("parent") for g in groups}
    edges = [dict(e) for e in graph["edges"]]
    links = graph.get("links", {})
    carried, taken = {}, set()

    def kind_of(n):
        return WRAPPER_TYPES.get(node_type(n or {}))

    def ancestry(gid):
        out = set()
        while gid:
            out.add(gid); gid = parent_of.get(gid)
        return out

    def container(gid, kind, w, label, detail, home, k=0):
        groups.append({"id": gid, "kind": kind, "label": label, "detail": detail, "parent": home, "wraps": w["id"],
                       "state": w.get("state") or "observed", "title": " ".join(filter(None, [label, detail]))})
        parent_of[gid] = home
    badge_sources = {e["source"] for e in edges if is_badge_edge(e, known)}
    for wid in [n["id"] for n in graph["nodes"]]:
        w = nodes.get(wid)
        kind = kind_of(w)
        if kind not in {"target-group", "autoscaling"} or links.get(wid) or wid in badge_sources:
            continue
        if kind == "target-group":  # registered targets, in either direction; the load balancer that forwards to it is no member
            def registered(e):
                other = e["target"] if e["source"] == wid else e["source"]
                return other in nodes and not kind_of(nodes[other]) and node_type(nodes[other]) != "elbv2.load-balancer"
            mine = [e for e in edges if wid in (e["source"], e["target"]) and e["source"] != e["target"] and registered(e)]
        else:
            mine = [e for e in edges if wid in (e["source"], e["target"]) and node_type(nodes.get(e["target"] if e["source"] == wid else e["source"]) or {}) == "ec2.instance"]
        mine = [e for e in mine if e["id"] not in taken]
        member_of = lambda e: e["target"] if e["source"] == wid else e["source"]  # noqa: E731
        own_side = lambda e: e.get("source_resources" if e["source"] == wid else "target_resources") or []  # noqa: E731
        members = list(dict.fromkeys(member_of(e) for e in mine))
        if not members:
            continue
        # One container per target group, when every membership edge names exactly one and each one's members share a zone.
        per = {}
        if kind == "target-group" and w.get("members") and all(len(own_side(e)) == 1 for e in mine):
            for e in mine:
                per.setdefault(own_side(e)[0], []).append(e)
            homes = {t: {nodes[member_of(e)].get("group") for e in es} for t, es in per.items()}
            if set(per) != {m["id"] for m in w["members"]} or any(len(h) != 1 or None in h or (w.get("group") and w["group"] not in ancestry(next(iter(h)))) for h in homes.values()):
                per = {}
        if per:
            order = [m["id"] for m in w["members"] if m["id"] in per]
            ids = {}
            for k, tg in enumerate(order):
                gid = "~wrap:" + wid + (f"~{k}" if k else "")
                label, detail = member_lines(w, [tg], kind, say)
                container(gid, kind, w, label, detail, next(iter({nodes[member_of(e)].get("group") for e in per[tg]})), k)
                for e in per[tg]:
                    nodes[member_of(e)]["group"] = gid
                carried[gid] = per[tg]
                taken |= {e["id"] for e in per[tg]}
                ids[tg] = gid
            del nodes[wid]
            extra = []
            for e in edges:
                if e["id"] in taken or wid not in (e["source"], e["target"]):
                    continue
                end = "target" if e["target"] == wid else "source"
                ends = [ids[t] for t in e.get(f"{end}_resources") or [] if t in ids] or [ids[order[0]]]
                e[end] = ends[0]
                for j, other in enumerate(ends[1:], 1):
                    extra.append(dict(e, id=f"{e['id']}~{j}", label="", repeat_of=e["id"], **{end: other}))
            edges += extra
            continue
        homes = {nodes[m].get("group") for m in members}
        if len(homes) != 1:
            continue
        home = homes.pop()
        if home is None or (w.get("group") and w["group"] not in ancestry(home)):
            continue
        gid = "~wrap:" + wid
        named = member_lines(w, [m["id"] for m in w.get("members") or []], kind, say) if len(w.get("members") or []) == 1 else None
        label, detail = named or (w.get("label", ""), visible_detail(w.get("detail"), w.get("label", "")))
        container(gid, kind, w, label, detail, home)
        for m in members:
            nodes[m]["group"] = gid
        carried[gid] = mine
        taken |= {e["id"] for e in mine}
        del nodes[wid]
        for e in edges:
            if e["id"] not in taken:
                e["source"] = gid if e["source"] == wid else e["source"]
                e["target"] = gid if e["target"] == wid else e["target"]
    framed = {}
    for e in edges:
        if e["id"] not in taken and e["source"] in nodes and kind_of(known.get(e["target"])) == "security-group" and is_badge_edge(e, known):
            framed.setdefault(e["source"], []).append(e)
    for src, mine in framed.items():
        sg = known.get(mine[0]["target"]) or {}
        ids = list(dict.fromkeys(x for e in mine for x in e.get("target_resources") or []))
        named = member_lines(sg, ids, "security-group", say)
        single = len(mine) == 1 and len(sg.get("resource_ids") or []) <= 1 and "×" not in str(sg.get("label", ""))
        label, detail = named or ((sg.get("label") if single and sg.get("label") else say("Security group")), "")
        gid = "~frame:" + src
        groups.append({"id": gid, "kind": "security-group", "label": label, "detail": detail, "parent": nodes[src].get("group"), "frame_for": src,
                       "title": " ".join(filter(None, [say("Security group"), label, detail]))})
        parent_of[gid] = nodes[src].get("group")
        nodes[src]["group"] = gid
        carried[gid] = mine
        taken |= {e["id"] for e in mine}
    return dict(graph, nodes=[nodes[n["id"]] for n in graph["nodes"] if n["id"] in nodes], groups=groups,
                edges=[e for e in edges if e["id"] not in taken], carried=carried)


def category_of(node):
    kind = node_type(node)
    prefix = kind.split(".")[0].split("::")[0].lower()
    if kind.startswith("AWS::") and kind.count("::") == 2:
        prefix = kind.split("::")[1].lower()
    service = str(node.get("service") or prefix).lower()
    return CATEGORY_OF.get(kind) or CATEGORY_OF.get(prefix) or CATEGORY_OF.get(service) or "other", prefix if prefix in CATEGORY_OF else service


ARTIFACT_NAME = re.compile(r"artifact|pipeline|cicd|codebuild|build-cache", re.I)


def panel_groups(graph, say=lambda text: text):
    """The view graph with each regional services group of PANEL_MIN or more cards split into purpose sections
    (compute and containers, CI/CD, data, ...), drawn as small uppercase mono headings over a two-column grid. A
    bucket, rule, topic, queue, log group or identity joins the section of what it serves when it connects to CI/CD,
    observability or AI components (an artifact bucket by its name too). The sections are layout groups of the
    drawing only (no data-group-id); the graph's own groups and ids are unchanged."""
    groups = [dict(g) for g in graph.get("groups", [])]
    nodes = [dict(n) for n in graph["nodes"]]
    by_id = {n["id"]: n for n in nodes}
    nbr = neighbours(graph["edges"])
    kinds = {g["id"]: g.get("kind") or "" for g in groups}
    for g in [g for g in groups if (g.get("kind") or "") == "services"]:
        members = [n for n in nodes if n.get("group") == g["id"]]
        inside = {n["id"] for n in members}
        flow = sum(1 for e in graph["edges"] if e["source"] in inside and e["target"] in inside)
        beside_vpc = any(kinds.get(x["id"]) == "vpc" and x.get("parent") == g.get("parent") for x in groups)
        if len(members) < PANEL_MIN or not (beside_vpc or len(members) >= PANEL_ALONE) or flow > max(2, len(members) // 4):
            continue  # a group that is the drawing (a pipeline's stages) keeps its grid and its corridors
        fixed = {n["id"]: category_of(n) for n in members}
        chosen = {}
        for n in members:
            cat, prefix = fixed[n["id"]]
            if prefix in FLEXIBLE_CATEGORY:
                pulled = [fixed[o][0] if o in fixed else category_of(by_id[o])[0] for o in nbr.get(n["id"], []) if o in by_id]
                pulled = [c for c in pulled if c in PULLING_CATEGORIES]
                if pulled:
                    cat = max(sorted(set(pulled)), key=pulled.count)
                elif prefix == "s3" and ARTIFACT_NAME.search(str(n.get("label") or "")):
                    cat = "cicd"
            chosen[n["id"]] = cat
        present = [key for key, _ in CATEGORIES if key in chosen.values()]
        if len(present) < 2:
            continue
        titles = dict(CATEGORIES)
        for key in present:
            groups.append({"id": f"~cat:{g['id']}:{key}", "kind": "category", "label": say(titles[key]), "parent": g["id"], "category": key})
        for n in members:
            n["group"] = f"~cat:{g['id']}:{chosen[n['id']]}"
    return dict(graph, groups=groups, nodes=nodes)


def prepare(graph, say=lambda text: text):
    """The graph as one drawing lays it out: the services panel split by purpose, grouping resources turned into frames,
    and the bands of multi-subnet resources that sit inside their subnets marked `overlay` (drawn over them)."""
    out = wrap_groups(panel_groups(graph, say), say)
    bands = set(Layout(out).find_overlays())
    if bands:
        out = dict(out, groups=[dict(g, overlay=True) if g["id"] in bands else g for g in out["groups"]])
    return out


def draw_order(groups):
    """Group ids in drawing order: outer before inner, and a band drawn over its subnets after them, with its frames."""
    def lifted(gid):
        while gid in groups:
            if groups[gid].get("overlay"):
                return 2
            gid = groups[gid].get("parent")
        return 0
    index = {gid: i for i, gid in enumerate(groups)}
    return sorted(groups, key=lambda g: (group_depth(groups, g) + lifted(g), index[g]))


# ---------------------------------------------------------------------------
# Arrangement search: column counts, member order, rows slid under what they connect to
# ---------------------------------------------------------------------------
def anchor(boxes, iid, node_ids):
    x, y, w, h = boxes[iid]
    return (x + w / 2, y + h / 2)


def neighbours(edges):
    out = {}
    for e in edges:
        out.setdefault(e["source"], []).append(e["target"]); out.setdefault(e["target"], []).append(e["source"])
    return out


def align_line(lay, boxes, line, x0, x1, nbr, node_ids, gap=GAP_X):
    """Slide one row of nodes (and frames) sideways, keeping their order: each under the mean position of what it
    connects to outside the row, the others centred, `gap` apart at least, inside [x0, x1]."""
    units = sorted(line, key=lambda u: boxes[u][0])
    packed = sum(boxes[u][2] for u in units) + gap * (len(units) - 1)
    if packed > x1 - x0 + 0.5:
        return
    inside = {u: set(lay.contents(u)) for u in units}
    in_row = set().union(*inside.values())
    desired, x = {}, x0 + (x1 - x0 - packed) / 2 // GRID * GRID
    for u in units:
        others = [o for i in inside[u] for o in nbr.get(i, ()) if o not in in_row and o in boxes]
        if others:
            centre = sum(anchor(boxes, o, node_ids)[0] for o in others) / len(others)
            desired[u] = round((centre - boxes[u][2] / 2) / GRID) * GRID
        else:
            desired[u] = x
        x += boxes[u][2] + gap
    seq = units  # the order is reorder()'s choice; here the row only slides
    pos = [desired[u] for u in seq]
    widths = [boxes[u][2] for u in seq]
    for i in range(len(seq)):
        pos[i] = max(pos[i], x0 if i == 0 else pos[i - 1] + widths[i - 1] + gap)
    for i in reversed(range(len(seq))):
        pos[i] = min(pos[i], x1 - widths[i] if i == len(seq) - 1 else pos[i + 1] - gap - widths[i])
    if pos[0] < x0 - 0.5:
        return
    for u, p in zip(seq, pos):
        if abs(p - boxes[u][0]) > 0.1:
            lay.shift(boxes, u, p - boxes[u][0])


def align_rows(lay, boxes, edges, passes=2):
    node_ids = set(lay.nodes)
    nbr = neighbours(edges)
    order = sorted(lay.groups, key=lambda g: group_depth(lay.groups, g))
    for _ in range(passes):
        for gid in order:
            if gid not in boxes:
                continue
            gx, gy, gw, gh = boxes[gid]
            for line in lay.lines.get(gid, []):
                align_line(lay, boxes, line, gx + lay.pad(gid), gx + gw - lay.pad(gid), nbr, node_ids, lay.gap_x.get(gid, GAP_X))


def segments_cross(a, b, c, d):
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-9 else (1 if v > 0 else -1)
    return orient(a, b, c) * orient(a, b, d) < 0 and orient(c, d, a) * orient(c, d, b) < 0


def segment_meets_box(a, b, box):
    """True when the straight segment a-b passes through `box` (Liang-Barsky clipping)."""
    x, y, w, h = box
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - x), (dx, x + w - a[0]), (-dy, a[1] - y), (dy, y + h - a[1])):
        if abs(p) < 1e-9:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


def layout_cost(lay, boxes, edges):
    """A quick estimate of how hard the connectors will be to follow: straight-line length between the ends, crossings
    between those lines, components in their way, and the drawing's size."""
    node_ids = set(lay.nodes)
    lines = [(e["source"], e["target"], anchor(boxes, e["source"], node_ids), anchor(boxes, e["target"], node_ids)) for e in edges]
    length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for _, _, a, b in lines)
    crossings = sum(1 for i in range(len(lines)) for j in range(i + 1, len(lines))
                    if not {lines[i][0], lines[i][1]} & {lines[j][0], lines[j][1]} and segments_cross(lines[i][2], lines[i][3], lines[j][2], lines[j][3]))
    blockers = 0
    inner = {i: set(lay.contents(i)) for s, t, _, _ in lines for i in (s, t) if i in lay.groups}
    for s, t, a, b in lines:
        skip = {s, t} | inner.get(s, set()) | inner.get(t, set())
        for nid in node_ids:
            if nid not in skip:
                x, y, w, h = boxes[nid]
                blockers += segment_meets_box(a, b, (x + 8, y + 8, w - 16, h - 16))
    xs = [b[0] for b in boxes.values()] + [b[0] + b[2] for b in boxes.values()]
    ys = [b[1] for b in boxes.values()] + [b[1] + b[3] for b in boxes.values()]
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    return length + 220 * crossings + 160 * blockers + size_cost(width, height)


def size_cost(width, height):
    """What a drawing's size costs its reader: height and area (empty space between groups), more when it is taller than
    4:3 landscape, and much more for every pixel beyond FIT_W (the report would shrink it below 1:1)."""
    return (height + 0.25 * width + AREA * width * height + ASPECT * max(0, height - 0.75 * width)
            + 400 * max(0, width - FIT_W))


def reorder(lay, boxes, edges):
    """Each group's members sorted by the mean position of what they connect to (rows by height, then left to right);
    a member with no connection keeps its place. Ties keep the current order, so the result is deterministic."""
    node_ids = set(lay.nodes)
    nbr = neighbours(edges)
    order = {}
    for gid, units in lay.units.items():
        if len(units) < 2:
            continue
        keyed = []
        for i, u in enumerate(units):
            inside = set(lay.contents(u))
            others = [o for x in inside for o in nbr.get(x, ()) if o not in inside and o in boxes]
            if others:
                pts = [anchor(boxes, o, node_ids) for o in others]
                keyed.append(((sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)), i, u))
            else:
                keyed.append((anchor(boxes, u, node_ids), i, u))
        cols = max(1, lay.used_cols.get(gid, len(units)))
        if cols >= len(units):
            new = [u for _, _, u in sorted(keyed, key=lambda k: (k[0][0], k[1]))]
        else:
            by_y = sorted(keyed, key=lambda k: (k[0][1], k[1]))
            new = []
            for r in range(0, len(by_y), cols):
                new += [u for _, _, u in sorted(by_y[r:r + cols], key=lambda k: (k[0][0], k[1]))]
        order[gid] = new
    return order


FINALISTS = 6   # arrangements with the lowest estimate that are routed in full before one is chosen
AREA, ASPECT = 1 / 1000, 4


def arrange(graph, badge_ids, finalists=None):
    """Boxes of the drawing: for every group the column count and member order, found by a deterministic local search
    (barycentre ordering passes, then each group's column options in turn) on a quick estimate (layout_cost), with rows
    slid under what they connect to. The FINALISTS best arrangements are then routed in full and the one whose
    connectors are easiest to follow (route_score) wins; besides the lowest estimates, the best arrangement of every
    column choice for a family of sibling groups (a pipeline's stages as lanes, two wide, ...) is routed too, since an
    estimate cannot see bends. `finalists=0` returns the best estimate. Returns (Layout, boxes)."""
    tried = {}

    def build(cols, order):
        key = json.dumps([sorted(cols.items()), sorted((k, v) for k, v in order.items())])
        if key not in tried:
            lay = Layout(graph, cols, order)
            boxes = lay.run()
            routed = [e for e in graph["edges"] if e["id"] not in badge_ids and e["source"] in boxes and e["target"] in boxes and e["source"] != e["target"]]
            align_rows(lay, boxes, routed)
            tried[key] = (layout_cost(lay, boxes, routed), cols, order, lay, boxes, routed, len(tried))
        return tried[key]
    def polish(start):
        """`start` after barycentre reordering passes, while they lower the estimate."""
        for _ in range(4):
            new = reorder(start[3], start[4], start[5])
            if new == start[2]:
                break
            trial = build(start[1], new)
            if trial[0] >= start[0] - 0.5:
                break
            start = trial
        return start
    best = build({}, {})
    if not best[5]:
        return best[3], best[4]
    for _ in range(2):
        improved = False
        trial = polish(best)
        if trial is not best:
            best, improved = trial, True
        lay = best[3]
        for family in sibling_families(lay) + subnet_family(lay):  # stages of a pipeline, or every subnet: all as columns, or all two wide
            for c in (1, 2):
                trial = polish(build(dict(best[1], **{gid: c for gid in family}), best[2]))
                if trial[0] < best[0] - 0.5:
                    best, improved = trial, True
        lay = best[3]
        for gid in [g for g in lay.groups if lay.kind(g) not in FIXED_COLUMNS and gid_items(lay, g) >= 2]:
            current = lay.used_cols.get(gid)
            for c in column_options(gid_items(lay, gid), lay.kind(gid), lay.inner(gid)):
                if c == current:
                    continue
                trial = build(dict(best[1], **{gid: c}), best[2])
                if trial[0] < best[0] - 0.5:
                    best, improved, current = trial, True, c
        if not improved:
            break
    ranked = sorted(tried.values(), key=lambda t: (t[0], t[6]))
    if finalists == 0:
        return ranked[0][3], ranked[0][4]
    chosen, families = ranked[:FINALISTS if finalists is None else finalists], sibling_families(best[3])
    for t in ranked:
        key = [t[3].used_cols.get(g) for family in families for g in family]
        if len(chosen) < FINALISTS + 3 and all([c.used_cols.get(g) for family in families for g in family] != key for c in [x[3] for x in chosen]):
            chosen.append(t)
    scored = [(route_score(graph, t[4], route_edges(graph, t[4], badge_ids)), t[6], t) for t in chosen]
    chosen = min(scored, key=lambda s: (s[0], s[1]))[2]
    return chosen[3], chosen[4]


def route_score(graph, boxes, routes):
    """How hard the routed connectors are to follow, in the units of layout_cost: length, crossings, overlaps, bends,
    connectors no path was found for, and the drawing's size."""
    fallback = len(routes.get("__fallback__", []))
    lines = [pts for eid, (pts, _) in ((k, v) for k, v in routes.items() if k != "__fallback__")]
    length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for pts in lines for a, b in zip(pts, pts[1:]))
    bends = sum(max(0, len(pts) - 2) for pts in lines)
    segs = [[(a, b) for a, b in zip(pts, pts[1:]) if abs(a[0] - b[0]) + abs(a[1] - b[1]) > 0.5] for pts in lines]
    crossings = overlaps = 0
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            for a, b in segs[i]:
                for c, d in segs[j]:
                    kind = segment_relation(a, b, c, d)
                    crossings += kind == "cross"; overlaps += kind == "overlap"
    xs = [b[0] for b in boxes.values()] + [b[0] + b[2] for b in boxes.values()]
    ys = [b[1] for b in boxes.values()] + [b[1] + b[3] for b in boxes.values()]
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    return length + 220 * crossings + 300 * overlaps + 40 * bends + 5000 * fallback + size_cost(width, height)


def sibling_families(lay):
    """Groups of three or more sibling groups of nodes only (the stages of a pipeline, the tiers of a region)."""
    out = []
    for parent in list(lay.groups) + [None]:
        kids = lay.children[parent] if parent else lay.roots
        family = [k for k in kids if not lay.children[k] and lay.members[k] and lay.kind(k) not in {"az", "subnet", "category"} | WRAP_KINDS]
        if len(family) >= 3:
            out.append(family)
    return out


def subnet_family(lay):
    """The subnets holding two or more items, as one family: the AZ columns share one width, so a narrower grid in
    one subnet only helps when every subnet takes it."""
    family = [g for g in lay.groups if lay.kind(g) == "subnet" and gid_items(lay, g) >= 2]
    return [family] if family else []


def gid_items(lay, gid):
    """How many items the group's grid holds (the VPC: its row of VPC-level nodes)."""
    if lay.kind(gid) == "vpc":
        return len([u for u in lay.units.get(gid, []) if not (u in lay.nodes and node_type(lay.nodes[u]) in GATEWAYS | VPC_TOP)])
    return len([c for c in lay.children[gid] if not lay.is_wrap(c)]) + len(lay.units.get(gid, []))


# ---------------------------------------------------------------------------
# Connectors
# ---------------------------------------------------------------------------
def group_title(group, width):
    """The lines of a zone's title in a box `width` wide (beside the badge when it has one), two at most."""
    badge = zone_style(group)[1][2]
    return wrap(group.get("label", ""), GROUP_LABEL_SIZE, width - (32 if badge else 8) - 8, 2, True)


def wrap_title_lines(group, box_w):
    """1 when a frame's or container's name and short id fit on one line of its title band, else 2."""
    if not group.get("detail"):
        return 1
    badge = 22 if ZONES.get(group.get("kind"), ZONES["other"])[2] else 6
    need = text_width(str(group.get("label") or ""), WRAP_LABEL_SIZE, True) + 8 + text_width(str(group["detail"]), ID_SIZE, mono=True)
    return 1 if need <= box_w - badge - 6 else 2


def heading_text(group):
    return str(group.get("label") or "").upper()


def group_headers(graph, boxes):
    """The title band of each group (badge and label), which connectors and edge labels keep clear of."""
    out = []
    for g in graph.get("groups", []):
        if g["id"] not in boxes:
            continue
        x, y, w, h = boxes[g["id"]]
        if (g.get("kind") or "") in WRAP_KINDS:
            badge = 22 if ZONES.get(g.get("kind"), ZONES["other"])[2] else 6
            label_w = text_width(str(g.get("label") or ""), WRAP_LABEL_SIZE, True)
            detail_w = text_width(str(g.get("detail") or ""), ID_SIZE, mono=True) if g.get("detail") else 0
            if wrap_title_lines(g, w) == 1:
                out.append((x, y, min(w, badge + label_w + (8 + detail_w if detail_w else 0) + 10), 18))
            else:
                out.append((x, y, min(w, badge + max(label_w, detail_w) + 10), 34))
        elif (g.get("kind") or "") == "category":
            out.append((x, y, min(w, text_width(heading_text(g), HEADING_SIZE, mono=True, spacing=1.2) + 8), 18))
        else:
            lines, _ = group_title(g, w)
            out.append((x, y, min(w, 34 + max([text_width(line, GROUP_LABEL_SIZE, True) for line in lines] or [0]) + 10), 24 + TITLE_LH * (max(1, len(lines)) - 1)))
    return out


TURN = 10       # a bend costs as much as this many cells of length: one-bend routes win over stairs
CROSS = 14      # crossing another connector
OVERLAP = 80    # running on top of another connector
NEAR = 3        # running in the cell right beside another connector
HALO = 2        # running in the cell right beside a component
BORDER = 3      # running along, or crossing, a group border
TITLE = 400     # crossing a group title (only when there is no other way; the QA then fails the render)
INTERIOR = 2    # running through a group that holds neither end (a connector keeps to the corridors between groups)
GREED = 1.4     # the A* heuristic is weighted: a route within a few percent of the cheapest, found much faster
INF = float("inf")
SIDES = {"right": 0, "left": 1, "bottom": 2, "top": 3}
DX, DY, REVERSE = (1, -1, 0, 0), (0, 0, 1, -1), (1, 0, 3, 2)


def route_edges(graph, boxes, badge_ids, cell=GRID):
    """Orthogonal connectors that go around nodes. Edges are routed shortest first; each one is an A* search on a grid
    of `cell`-px cells from every free port of the source (four sides, ports spread along the icon) to every free port of
    the target, so the search picks the sides and ports that need the fewest bends. Bends, crossings, running beside or
    on top of another connector, hugging a component and crossing group borders or titles all cost extra. Connectors to
    a container (a target group drawn around its members) end at its border. Returns {edge id: (points, None)} and
    "__fallback__": the edges no path was found for (drawn straight; the QA fails them)."""
    routes = {"__fallback__": []}
    node_ids = {n["id"] for n in graph["nodes"] if n["id"] in boxes}
    edges = [e for e in graph["edges"] if e["id"] not in badge_ids and e["source"] in boxes and e["target"] in boxes and e["source"] != e["target"]]
    if not edges:
        return routes
    min_x = math.floor((min(b[0] for b in boxes.values()) - 4 * cell) / cell) * cell - cell / 2
    min_y = math.floor((min(b[1] for b in boxes.values()) - 4 * cell) / cell) * cell - cell / 2
    max_x = max(b[0] + b[2] for b in boxes.values()) + 4 * cell
    max_y = max(b[1] + b[3] for b in boxes.values()) + 4 * cell
    cols, nrows = int((max_x - min_x) // cell) + 1, int((max_y - min_y) // cell) + 1
    size = cols * nrows
    blocked, toll = bytearray(size), [0] * size
    used_h, used_v = bytearray(size), bytearray(size)

    def cell_of(x, y):
        return (min(cols - 1, max(0, int((x - min_x) // cell))), min(nrows - 1, max(0, int((y - min_y) // cell))))

    def centre(c):
        return (min_x + (c % cols + 0.5) * cell, min_y + (c // cols + 0.5) * cell)

    def raise_toll(cx, cy, value):
        if 0 <= cx < cols and 0 <= cy < nrows:
            toll[cy * cols + cx] = max(toll[cy * cols + cx], value)
    for g in graph.get("groups", []):
        if g["id"] not in boxes or (g.get("kind") or "") == "category":
            continue
        x, y, w, h = boxes[g["id"]]
        (c0x, c0y), (c1x, c1y) = cell_of(x, y), cell_of(x + w, y + h)
        for cx in range(c0x, c1x + 1):
            raise_toll(cx, c0y, BORDER); raise_toll(cx, c1y, BORDER)
        for cy in range(c0y, c1y + 1):
            raise_toll(c0x, cy, BORDER); raise_toll(c1x, cy, BORDER)
    cards = card_boxes(graph, boxes, badge_ids)
    for nid in node_ids:
        x, y, w, h = boxes[nid]
        (c0x, c0y), (c1x, c1y) = cell_of(x - 3, y - 3), cell_of(x + w + 3, y + h + 3)
        for cy in range(c0y, c1y + 1):
            for cx in range(c0x, c1x + 1):
                blocked[cy * cols + cx] = 1
        for cx in range(c0x - 1, c1x + 2):
            raise_toll(cx, c0y - 1, HALO); raise_toll(cx, c1y + 1, HALO)
        for cy in range(c0y - 1, c1y + 2):
            raise_toll(c0x - 1, cy, HALO); raise_toll(c1x + 1, cy, HALO)
    for x, y, w, h in group_headers(graph, boxes):
        (c0x, c0y), (c1x, c1y) = cell_of(x, y), cell_of(x + w, y + h)
        for cy in range(c0y, c1y + 1):
            for cx in range(c0x, c1x + 1):
                toll[cy * cols + cx] = TITLE
    # the innermost group around each cell (security group frames aside), to keep connectors out of unrelated groups
    groups = {g["id"]: g for g in graph.get("groups", []) if g["id"] in boxes}
    index = {gid: i for i, gid in enumerate(groups)}
    owner = [-1] * size
    for gid in draw_order(groups):
        if (groups[gid].get("kind") or "") in {"security-group", "category"}:
            continue
        x, y, w, h = boxes[gid]
        (c0x, c0y), (c1x, c1y) = cell_of(x + 1, y + 1), cell_of(x + w - 1, y + h - 1)
        for cy in range(c0y, c1y + 1):
            owner[cy * cols + c0x: cy * cols + c1x + 1] = [index[gid]] * (c1x - c0x + 1)
    parent_of = {n["id"]: n.get("group") for n in graph["nodes"]}
    parent_of.update({gid: g.get("parent") for gid, g in groups.items()})

    def around(item):
        out, item = set(), item if item in groups else parent_of.get(item)
        while item in groups:
            out.add(index[item]); item = parent_of.get(item)
        return out
    taken = {}  # (item, side) -> slot coordinates in use

    def slots(item, side):
        """(coordinate along the side, cost) of the ports of one side: on a node across the middle of its card (no
        bottom port when a caption or chips hang under the card), on a container along the middle of its side; the
        middle first."""
        x, y, w, h = boxes[item]
        if item in node_ids:
            cx, cy, cw, ch = cards[item]
            if side == "bottom" and (y + h) - (cy + ch) > SPOF_PAD + 0.5:
                return []
            lo, hi = (cy + 8, cy + ch - 8) if side in {"left", "right"} else (cx + 16, cx + cw - 16)
        else:
            lo, hi = (y + 32, y + h - 12) if side in {"left", "right"} else (x + w * 0.25, x + w * 0.75)
        origin = min_y if side in {"left", "right"} else min_x
        k0, k1 = math.ceil((lo - origin) / cell - 0.5), math.floor((hi - origin) / cell - 0.5)
        mid = (lo + hi) / 2
        values = sorted((origin + (k + 0.5) * cell for k in range(k0, k1 + 1)), key=lambda v: (abs(v - mid), v))
        used = taken.get((item, side), set())
        return [(v, 0.6 * i) for i, v in enumerate(values[:9]) if v not in used]

    def port(item, side, v):
        """(point on the box, point on the card or None, first free cell outside)."""
        x, y, w, h = boxes[item]
        p = {"left": (x, v), "right": (x + w, v), "top": (v, y), "bottom": (v, y + h)}[side]
        reach = None
        if item in node_ids:
            cx, cy, cw, ch = cards[item]
            edge = {"left": (cx, v), "right": (cx + cw, v), "top": (v, cy), "bottom": (v, cy + ch)}[side]
            reach = edge if abs(edge[0] - p[0]) + abs(edge[1] - p[1]) > 0.5 else None
        d = SIDES[side]
        cx, cy = cell_of(p[0] + DX[d] * (cell / 2 + 1), p[1] + DY[d] * (cell / 2 + 1))
        for _ in range(16):
            if not blocked[cy * cols + cx]:
                break
            cx, cy = min(cols - 1, max(0, cx + DX[d])), min(nrows - 1, max(0, cy + DY[d]))
        return p, reach, cy * cols + cx

    def search(starts, goals, allowed):
        gxs, gys = [c % cols for c in goals], [c // cols for c in goals]
        gx0, gx1, gy0, gy1 = min(gxs), max(gxs), min(gys), max(gys)

        def h(c):
            cx, cy = c % cols, c // cols
            dx = gx0 - cx if cx < gx0 else cx - gx1 if cx > gx1 else 0
            dy = gy0 - cy if cy < gy0 else cy - gy1 if cy > gy1 else 0
            return (dx + dy + (TURN if dx and dy else 0)) * GREED
        heap, best, parent, finals, origin = [], [INF] * (size * 4), {}, [], {}
        for c, d, g0, info in starts:
            key = c * 4 + d
            if g0 < best[key]:
                best[key], parent[key], origin[key] = g0, None, info
                heapq.heappush(heap, (g0 + h(c), g0, key))
        while heap:
            f, g, key = heapq.heappop(heap)
            if key < 0:
                last, info = finals[-key - 1]
                path = []
                while last is not None:
                    path.append(last); first = last; last = parent[last]
                return [k // 4 for k in reversed(path)], origin[first], info
            if g > best[key]:
                continue
            c, d = divmod(key, 4)
            for inward, info, cost in goals.get(c, ()):
                total = g + cost + (0 if d == inward else TURN)
                finals.append((key, info))
                heapq.heappush(heap, (total, total, -len(finals)))
            cx, cy = c % cols, c // cols
            for nd in range(4):
                if nd == REVERSE[d]:
                    continue
                nx, ny = cx + DX[nd], cy + DY[nd]
                if not (0 <= nx < cols and 0 <= ny < nrows):
                    continue
                nc = ny * cols + nx
                if blocked[nc] and nc not in goals:
                    continue
                step = 1 + toll[nc] + (TURN if nd != d else 0) + (INTERIOR if owner[nc] >= 0 and owner[nc] not in allowed else 0)
                if nd < 2:
                    step += OVERLAP if used_h[nc] else CROSS if used_v[nc] else 0
                    if (ny > 0 and used_h[nc - cols]) or (ny < nrows - 1 and used_h[nc + cols]):
                        step += NEAR
                else:
                    step += OVERLAP if used_v[nc] else CROSS if used_h[nc] else 0
                    if (nx > 0 and used_v[nc - 1]) or (nx < cols - 1 and used_v[nc + 1]):
                        step += NEAR
                ng, nkey = g + step, nc * 4 + nd
                if ng < best[nkey]:
                    best[nkey], parent[nkey] = ng, key
                    heapq.heappush(heap, (ng + h(nc), ng, nkey))
        return None

    def mid(item):
        x, y, w, h = boxes[item]
        return (x + w / 2, y + h / 2)
    edges.sort(key=lambda e: (abs(mid(e["source"])[0] - mid(e["target"])[0]) + abs(mid(e["source"])[1] - mid(e["target"])[1])))
    for e in edges:
        s, t = e["source"], e["target"]
        starts, goals = [], {}
        for side, d in SIDES.items():
            for v, cost in slots(s, side):
                p, reach, c = port(s, side, v)
                starts.append((c, d, cost, (side, v, p, reach)))
            for v, cost in slots(t, side):
                p, reach, c = port(t, side, v)
                goals.setdefault(c, []).append((REVERSE[d], (side, v, p, reach), cost))
        found = search(starts, goals, around(s) | around(t)) if starts and goals else None
        if not found:
            a, b = mid(s), mid(t)
            routes[e["id"]] = ([a, b], None)
            routes["__fallback__"].append(e["id"])
            continue
        cells, (s_side, s_v, a, a_reach), (t_side, t_v, b, b_reach) = found
        for i in range(len(cells) - 1):
            horizontal = abs(cells[i + 1] - cells[i]) == 1
            for c in (cells[i], cells[i + 1]):
                (used_h if horizontal else used_v)[c] = 1
        taken.setdefault((s, s_side), set()).add(s_v)
        taken.setdefault((t, t_side), set()).add(t_v)
        pts = ([a_reach] if a_reach else []) + [a] + [centre(c) for c in cells] + [b] + ([b_reach] if b_reach else [])
        routes[e["id"]] = (simplify(pts), None)
    return routes


def simplify(pts):
    """Drop points that lie on a straight run between their neighbours (and repeated points)."""
    out = []
    for p in pts:
        if out and abs(out[-1][0] - p[0]) < 0.5 and abs(out[-1][1] - p[1]) < 0.5:
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (abs(a[0] - b[0]) < 0.5 and abs(b[0] - p[0]) < 0.5) or (abs(a[1] - b[1]) < 0.5 and abs(b[1] - p[1]) < 0.5):
                out[-1] = p; continue
        out.append(p)
    return out


LABEL_FORMS = ((200, 1), (112, 2), (72, 3))   # (wrap width, lines): a connector tag tries the widest form first


def boxes_meet(a, b, pad=0):
    return a[0] - pad < b[0] + b[2] and b[0] - pad < a[0] + a[2] and a[1] - pad < b[1] + b[3] and b[1] - pad < a[1] + a[3]


def segment_hits(box, a, b):
    """True when the orthogonal segment a-b passes through `box`."""
    x, y, w, h = box
    if abs(a[1] - b[1]) < 0.5:
        return y <= a[1] <= y + h and min(a[0], b[0]) <= x + w and max(a[0], b[0]) >= x
    return x <= a[0] <= x + w and min(a[1], b[1]) <= y + h and max(a[1], b[1]) >= y


def place_labels(graph, routes, boxes, badge_ids, headers, extent, first=1):
    """A position for every edge label that covers no node, no group title and no other label and that no other
    connector crosses, beside its own line (wrapped narrower when that fits a gap). A label that fits nowhere becomes a
    numbered marker on its connector, explained under the legend. Returns ({edge id: placement}, [(number, text)])."""
    node_boxes = [boxes[n["id"]] for n in graph["nodes"] if n["id"] in boxes]
    segments = {eid: list(zip(pts, pts[1:])) for eid, (pts, _) in routes.items()}
    placed, keyed, out = [], [], {}
    x0, y0, x1, y1 = extent

    def free(box):
        if box[0] < x0 or box[1] < y0 or box[0] + box[2] > x1 or box[1] + box[3] > y1:
            return False
        return not any(boxes_meet(box, b, 2) for b in node_boxes) and not any(boxes_meet(box, h, 1) for h in headers) and not any(boxes_meet(box, b, 2) for b in placed)

    def crossed(box, eid):
        return any(segment_hits(box, a, b) for other, segs in segments.items() if other != eid for a, b in segs)
    borders = []  # group outlines: a label sitting on one reads as the group's caption
    for g in graph.get("groups", []):
        if g["id"] in boxes:
            gx, gy, gw, gh = boxes[g["id"]]
            borders += [((gx, gy), (gx + gw, gy)), ((gx, gy + gh), (gx + gw, gy + gh)), ((gx, gy), (gx, gy + gh)), ((gx + gw, gy), (gx + gw, gy + gh))]

    def on_border(box):
        return any(segment_hits(box, a, b) for a, b in borders)
    edges = [e for e in graph["edges"] if e["id"] in routes and e["id"] not in badge_ids and " ".join(str(e.get("label") or "").split())]
    for e in sorted(edges, key=lambda e: (-len(edge_tag(e.get("label"))), e["id"])):
        text = edge_tag(e["label"])
        segs = sorted(segments[e["id"]], key=lambda ab: -(abs(ab[0][0] - ab[1][0]) + abs(ab[0][1] - ab[1][1])))
        measure = lambda s: text_width(s, EDGE_LABEL_SIZE, mono=True, spacing=LABEL_SPACING)  # noqa: E731
        longest_word = max(measure(word) for word in text.split(" "))
        forms = []
        for width, max_lines in LABEL_FORMS:
            lines, cut = wrap(text, EDGE_LABEL_SIZE, width, max_lines, mono=True, spacing=LABEL_SPACING)
            if not cut and width >= longest_word and not any(f[0] == lines for f in forms):  # a narrower form may not cut a word
                forms.append((lines, snap(max(measure(line) for line in lines) + 6, 2), len(lines) * EDGE_LABEL_LH + 3))

        def find(strict):
            for lines, w, h in forms:
                for a, b in segs:
                    horizontal = abs(a[1] - b[1]) < 0.5
                    if abs(a[0] - b[0]) + abs(a[1] - b[1]) < (24 if horizontal else 16):
                        continue
                    for frac in (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9):
                        px, py = a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac
                        for bx, by in ([(px - w / 2, py - h - 4), (px - w / 2, py + 4)] if horizontal else [(px + 5, py - h / 2), (px - 5 - w, py - h / 2)]):
                            box = (bx, by, w, h)
                            if free(box) and not crossed(box, e["id"]) and not (strict and on_border(box)):
                                return {"lines": lines, "box": box}
            return None
        spot = find(True) or find(False)
        if spot:  # beside its own line and crossed by no other: anything else reads as another line's label
            placed.append(spot["box"])
            out[e["id"]] = spot
            continue
        number = first + len(keyed)
        centre = None
        for a, b in segs:
            length = abs(a[0] - b[0]) + abs(a[1] - b[1])
            steps = max(1, int(length // GRID))
            for frac in (0.5, 0.3, 0.7, 0.15, 0.85) + tuple(k / steps for k in range(1, steps)):
                cx, cy = a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac
                if free((cx - 8, cy - 8, 16, 16)):
                    centre = (cx, cy); break
            if centre:
                break
        if centre is None:
            a, b = segs[0]
            centre = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        placed.append((centre[0] - 8, centre[1] - 8, 16, 16))
        keyed.append((number, " ".join(str(e["label"]).split())))
        out[e["id"]] = {"marker": number, "center": centre}
    return out, keyed


def points_to_path(pts, radius=8, hops=None):
    """An orthogonal polyline with rounded bends (quadratic corners of `radius`, smaller on short runs) and a small
    bridge (a half circle of HOP) where `hops` says it crosses a more important connector: {segment index: [distance
    from the segment's start]}."""
    if len(pts) < 2:
        return ""
    hops = hops or {}
    n = len(pts)
    length = lambda a, b: abs(b[0] - a[0]) + abs(b[1] - a[1])  # noqa: E731
    rad = [0.0] * n
    for i in range(1, n - 1):
        rad[i] = min(radius, length(pts[i - 1], pts[i]) / 2, length(pts[i], pts[i + 1]) / 2)
    out = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]
    for i in range(n - 1):
        a, b = pts[i], pts[i + 1]
        seg = length(a, b)
        ux, uy = ((b[0] - a[0]) / seg, (b[1] - a[1]) / seg) if seg else (0, 0)
        sweep = 1 if ux > 0 or uy > 0 else 0
        for t in sorted(hops.get(i, [])):
            if t - HOP < rad[i] + 4 or t + HOP > seg - rad[i + 1] - 4:
                continue
            h0, h1 = (a[0] + ux * (t - HOP), a[1] + uy * (t - HOP)), (a[0] + ux * (t + HOP), a[1] + uy * (t + HOP))
            out.append(f"L {h0[0]:.1f} {h0[1]:.1f} A {HOP} {HOP} 0 0 {sweep} {h1[0]:.1f} {h1[1]:.1f}")
        end = (b[0] - ux * rad[i + 1], b[1] - uy * rad[i + 1])
        out.append(f"L {end[0]:.1f} {end[1]:.1f}")
        if i + 1 < n - 1:
            c = pts[i + 2]
            nl = length(b, c)
            vx, vy = ((c[0] - b[0]) / nl, (c[1] - b[1]) / nl) if nl else (0, 0)
            out.append(f"Q {b[0]:.1f} {b[1]:.1f} {b[0] + vx * rad[i + 1]:.1f} {b[1] + vy * rad[i + 1]:.1f}")
    return " ".join(out)


EDGE_RANK = {"observed_configuration": 3, "observed": 3, "proposed": 3, "declared": 2, "unresolved": 1}


def crossing_hops(graph, routes, badge_edges):
    """Where each connector bridges another: at every crossing of a horizontal and a vertical run, the less important
    connector (declared before unconfirmed; among equals the later one) makes the hop, as aws-diagram-design asks.
    Returns {edge id: {segment index: [distance from the segment's start]}}."""
    order = [e for e in graph["edges"] if e["id"] in routes and e not in badge_edges]
    rank = {e["id"]: (EDGE_RANK.get(e.get("state") or "observed_configuration", 3), -i) for i, e in enumerate(order)}
    segs = {e["id"]: list(zip(routes[e["id"]][0], routes[e["id"]][0][1:])) for e in order}
    out = {}
    ids = [e["id"] for e in order]
    for i, ea in enumerate(ids):
        for eb in ids[i + 1:]:
            for ia, (a0, a1) in enumerate(segs[ea]):
                for ib, (b0, b1) in enumerate(segs[eb]):
                    ha, hb = abs(a0[1] - a1[1]) < 0.5, abs(b0[1] - b1[1]) < 0.5
                    if ha == hb:
                        continue
                    (h0, h1, ih, eh), (v0, v1, iv, ev) = ((a0, a1, ia, ea), (b0, b1, ib, eb)) if ha else ((b0, b1, ib, eb), (a0, a1, ia, ea))
                    x, y = v0[0], h0[1]
                    if not (min(h0[0], h1[0]) + 2 < x < max(h0[0], h1[0]) - 2 and min(v0[1], v1[1]) + 2 < y < max(v0[1], v1[1]) - 2):
                        continue
                    hopper, seg, start = (eh, ih, h0) if rank[eh] < rank[ev] else (ev, iv, v0)
                    out.setdefault(hopper, {}).setdefault(seg, []).append(abs(x - start[0]) + abs(y - start[1]))
    return out


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def is_public_subnet(group):
    """The graph's `public` flag (set from MapPublicIpOnLaunch by diagram.py); failing that, an English label that says so."""
    if "public" in group:
        return group.get("public") is True
    label = str(group.get("label", "")).lower()
    return "public" in label and "private" not in label


def zone_style(group):
    kind = group.get("kind") or "other"
    if kind == "subnet":
        kind = "public-subnet" if is_public_subnet(group) else "subnet"
    return kind, ZONES.get(kind, ZONES["other"])


def group_depth(groups, gid):
    depth = 0
    while groups[gid].get("parent") in groups:
        gid = groups[gid]["parent"]; depth += 1
    return depth


def renderer_words():
    """The renderer's own English words (legend lines, state tags, the legend heading, the panel's purpose headings),
    for a drawing in another language: the localizer translates these with the graph's labels and redraws."""
    out = ["Legend", "Connections", "Architecture", "View", "Network overview", "Current state", "Proposed state", LINK_LEGEND, CHIP_LEGEND,
           SPOF_LEGEND, AGGREGATE_LEGEND, EXTERNAL_LEGEND, SPAN_LEGEND]
    out += list(STATE_TAGS.values())
    out += [v[3] for v in STATES.values()] + [v[2] for v in EDGE_STATES.values()] + [v[3] for v in ZONES.values()]
    out += list(SUBNET_LEGEND.values()) + [title for _, title in CATEGORIES]
    return list(dict.fromkeys(out))


def graph_texts(graph):
    """Every label a reader sees in the drawing, whole (not wrapped into lines)."""
    out = [graph.get("title") or "", graph.get("subtitle") or "", graph.get("eyebrow") or ""]
    out += [g.get("label") or "" for g in graph.get("groups", [])]
    out += [n.get(k) or "" for n in graph.get("nodes", []) for k in ("label", "detail", "spof")]
    out += [e.get("label") or "" for e in graph.get("edges", [])]
    if isinstance(graph.get("overview"), dict):
        out += graph_texts(dict(graph["overview"], overview=None))
    return [t for t in dict.fromkeys(out) if t.strip()]


def translated_graph(graph, translate):
    g = json.loads(json.dumps(graph))
    for key in ("title", "subtitle", "eyebrow"):
        if g.get(key):
            g[key] = translate(g[key])
    for item in g.get("groups", []):
        if (item.get("kind") or "") == "subnet" and "public" not in item:
            item["public"] = is_public_subnet(item)  # decided on the English label, before it is translated
        if item.get("label"):
            item["label"] = translate(item["label"])
    for item in g.get("nodes", []):
        for key in ("label", "detail", "spof"):
            if item.get(key):
                item[key] = translate(item[key])
    for item in g.get("edges", []):
        if item.get("label"):
            item["label"] = translate(item["label"])
    if isinstance(g.get("overview"), dict):
        g["overview"] = translated_graph(g["overview"], translate)
    return g


# ---------------------------------------------------------------------------
# Views: a graph that does not fit one drawing at page width is drawn as views, one per VPC, then the services; a
# network overview (diagram.py network_overview) comes first. Every view is PAGE_W wide; the report shows one at a time.
# ---------------------------------------------------------------------------
SPLIT_NODES = 60           # more components than this, or a drawing taller than SPLIT_H at FIT_W, is drawn as views
SPLIT_H = 1800
SPLIT_CROSS = 0.3          # a graph with one VPC stays one drawing when more than this share of its connectors would run between views
SMALL_UNIT = 8             # a services view with this many components or fewer joins the one before it
VIEW_GAP = 32              # between the views stacked in the .aws.svg file
PART_HEAD = 32             # the view heading band
WRAPPERS = {"region", "cloud", "account"}


def group_tree(graph):
    """({group id: group}, {parent id or None: [child group ids]}, {group id or None: [node ids directly in it]})."""
    groups = {g["id"]: g for g in graph.get("groups", [])}
    children, members = {}, {}
    for g in graph.get("groups", []):
        children.setdefault(g.get("parent") if g.get("parent") in groups else None, []).append(g["id"])
    for n in graph["nodes"]:
        members.setdefault(n.get("group") if n.get("group") in groups else None, []).append(n["id"])
    return groups, children, members


def subtree(children, gid):
    out = [gid]
    for c in children.get(gid, []):
        out += subtree(children, c)
    return out


def view_units(graph):
    """The views a graph is cut into: every VPC its own view (the one with the most components first, so empty and
    default VPCs come last), then the services and other groups of each region, then groups outside any region. Returns
    ([{"sections": group ids drawn with their subtree, "holders": wrapper ids whose own components it draws, "label"}],
    {node id: unit index}). The wrappers around a unit (region, account, AWS Cloud) are drawn around it."""
    groups, children, members = group_tree(graph)
    kind = lambda gid: groups[gid].get("kind") or ""  # noqa: E731
    label = lambda gid: str(groups[gid].get("label") or gid)  # noqa: E731
    count = lambda gid: sum(len(members.get(x, [])) for x in subtree(children, gid))  # noqa: E731
    vpcs, rest = [], []

    def visit(gid):
        others = []
        for c in children.get(gid, []):
            if kind(c) == "vpc":
                vpcs.append(c)
            elif kind(c) in WRAPPERS:
                visit(c)
            else:
                others.append(c)
        if others or members.get(gid):
            rest.append({"sections": others, "holders": [gid],
                         "label": " · ".join([label(c) for c in others] + ([label(gid)] if kind(gid) == "region" else []))})
    for root in children.get(None, []):
        if kind(root) == "vpc":
            vpcs.append(root)
        elif kind(root) in WRAPPERS:
            visit(root)
        else:
            rest.append({"sections": [root], "holders": [], "label": label(root)})
    units = [{"sections": [v], "holders": [], "label": label(v)} for _, v in sorted(enumerate(vpcs), key=lambda iv: (-count(iv[1]), iv[0]))]
    size = lambda u: sum(count(s) for s in u["sections"]) + sum(len(members.get(h, [])) for h in u["holders"])  # noqa: E731
    merged = []
    for u in rest:
        if merged and (size(u) <= SMALL_UNIT or size(merged[-1]) <= SMALL_UNIT):
            merged[-1] = {"sections": merged[-1]["sections"] + u["sections"], "holders": merged[-1]["holders"] + u["holders"],
                          "label": merged[-1]["label"] + " · " + u["label"]}
        else:
            merged.append(u)
    units += merged
    owner = {}
    for i, u in enumerate(units):
        for s in u["sections"]:
            for gid in subtree(children, s):
                for nid in members.get(gid, []):
                    owner[nid] = i
        for h in u["holders"]:
            for nid in members.get(h, []):
                owner[nid] = i
    loose = members.get(None, [])
    for nid in loose:  # a component outside every group (the internet, users) goes where most of its connectors go
        votes = {}
        for e in graph["edges"]:
            far = e["target"] if e["source"] == nid else e["source"] if e["target"] == nid else None
            if far in owner:
                votes[owner[far]] = votes.get(owner[far], 0) + 1
        owner[nid] = max(sorted(votes), key=lambda k: votes[k]) if votes else 0
    return units, owner


def plan_views(graph, badge_ids):
    """None when one drawing fits the page (at most SPLIT_NODES components, FIT_W wide and SPLIT_H tall); else
    (units, {node: unit index}) from view_units. A graph with one VPC stays one drawing when most of its connectors
    would run between the views."""
    units, owner = view_units(graph)
    if len(units) < 2:
        return None
    groups = {g["id"]: g for g in graph.get("groups", [])}
    if len(graph["nodes"]) <= SPLIT_NODES:
        wrapped = prepare(graph)
        trial = arrange(wrapped, {e["id"] for e in wrapped["edges"] if is_badge_edge(e, {**wrapped.get("refs", {}), **{x["id"]: x for x in wrapped["nodes"]}})}, 0)[1]
        width = max(b[0] + b[2] for b in trial.values()) - min(b[0] for b in trial.values())
        height = max(b[1] + b[3] for b in trial.values()) - min(b[1] for b in trial.values())
        if width <= FIT_W and height <= SPLIT_H:
            return None
    if sum(1 for u in units for s in u["sections"] if (groups[s].get("kind") or "") == "vpc") <= 1:
        edges = [e for e in graph["edges"] if e["id"] not in badge_ids and e["source"] in owner and e["target"] in owner]
        cross = sum(1 for e in edges if owner[e["source"]] != owner[e["target"]])
        if cross > max(4, SPLIT_CROSS * len(edges)):
            return None  # the parts are too entangled: views would turn most connectors into chips
    return units, owner


def view_graph(graph, units, owner, index, offset, badge_ids, say):
    """The part of the graph one view draws. A connector to a component of another view is not a line: it is a chip
    under the component of this view ("→ Secrets Manager · View 3"), and the edge keeps its id on the first chip drawn.
    `offset` is the number of views before the first unit (the network overview)."""
    groups, children, _ = group_tree(graph)
    nodes = {n["id"]: n for n in graph["nodes"]}
    unit = units[index]
    keep = set()
    for gid in unit["sections"] + unit["holders"]:
        while gid:
            keep.add(gid); gid = groups[gid].get("parent") if groups[gid].get("parent") in groups else None
    for section in unit["sections"]:
        keep |= set(subtree(children, section))
    mine = [n for n in graph["nodes"] if owner.get(n["id"], 0) == index]
    ids = {n["id"] for n in mine}
    edges, refs, links = [], {}, {}
    for e in graph["edges"]:
        s_in, t_in = e["source"] in ids, e["target"] in ids
        if e["id"] in badge_ids:
            if s_in:
                edges.append(dict(e, drawn_as="badge")); refs[e["target"]] = nodes.get(e["target"]) or {}
            continue
        if s_in and t_in:
            edges.append(e)
        elif s_in or t_in:
            here, far = (e["source"], e["target"]) if s_in else (e["target"], e["source"])
            refs[far] = nodes.get(far) or {}
            links.setdefault(here, []).append({"edge": e, "dir": "out" if s_in else "in", "far": far, "view": owner.get(far, 0) + 1 + offset})
    return {"title": graph.get("title"), "groups": [g for g in graph.get("groups", []) if g["id"] in keep], "nodes": mine, "edges": edges,
            "refs": refs, "links": links, "heading": f"{say('View')} {index + 1 + offset}: {unit['label']}", "chip": unit["label"]}


def layout_view(graph, first=1, say=None):
    """Geometry of one drawing: the services panel split by purpose, grouping resources turned into containers, node
    and group boxes, routed connectors, edge labels (numbered from `first`)."""
    graph = prepare(graph, say or (lambda text: text))
    nodes_by_id = {**graph.get("refs", {}), **{n["id"]: n for n in graph["nodes"]}}
    badge_edges = [e for e in graph["edges"] if is_badge_edge(e, nodes_by_id)]
    badge_ids = {e["id"] for e in badge_edges}
    lay, boxes = arrange(graph, badge_ids)
    routes = route_edges(graph, boxes, badge_ids)
    straight = routes.pop("__fallback__", [])
    missing = [i for i in [g["id"] for g in graph.get("groups", [])] + [n["id"] for n in graph["nodes"]] if i not in boxes]
    if missing:
        raise RuntimeError(f"no geometry for {', '.join(missing[:8])}")
    extent = (min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()),
              max(b[0] + b[2] for b in boxes.values()), max(b[1] + b[3] for b in boxes.values()))
    headers = group_headers(graph, boxes)
    labels, keyed = place_labels(graph, routes, boxes, badge_ids, headers, extent, first)
    return {"graph": graph, "nodes": nodes_by_id, "badge_edges": badge_edges, "badge_ids": badge_ids, "boxes": boxes, "routes": routes,
            "straight": straight, "extent": extent, "headers": headers, "labels": labels, "keyed": keyed, "layout": lay}


def edge_title(e, nodes):
    label = " ".join(str(e.get("label") or "").split())
    ends = f'{(nodes.get(e["source"]) or {}).get("label") or e["source"]} → {(nodes.get(e["target"]) or {}).get("label") or e["target"]}'
    return f"{label}: {ends}" if label else ends


def edge_style(e):
    """(colour, dash, arrow marker id) of a connector in its state."""
    color, dash, _ = EDGE_STATES.get(e.get("state") or "observed_configuration", EDGE_STATES["observed_configuration"])
    return color, dash, MARKERS.get(color, "arrow")


MARKERS = {MUTED: "arrow", ACCENT: "arrow-accent", SOFT: "arrow-soft", BLUE: "arrow-blue"}


def state_tag(x, y, text, color):
    """A small filled tag sitting on the top border of a card or container, right-aligned at x."""
    tw = text_width(text, 8, True) + 10
    return (f'<rect x="{x - tw:.1f}" y="{y - 7:.1f}" width="{tw:.1f}" height="14" rx="3" fill="{color}"/>'
            f'<text x="{x - tw / 2:.1f}" y="{y + 3.3:.1f}" font-size="8" font-weight="700" fill="{PAPER}" text-anchor="middle">{esc(text)}</text>'), tw


def draw_card(n, box, parts, icon_set, say, notes):
    """SVG of one node: the card (outline by state, grey fill when external), the icon on the left, the name in bold,
    the configuration facts and the short resource id in mono, the state tag, and for a single point of failure the
    dashed red ring with its SPOF tag and the red italic caption under it."""
    x, y, w, h = box
    _, _, (mx, my, cw, ch), caption = parts
    cx, cy = x + mx, y + my
    state = n.get("state") or "observed"
    color, dash, sw, _ = STATES.get(state, STATES["observed"])
    if state in PLAIN_STATES | TAG_ONLY:
        color, dash, sw = CARD_LINE, None, 1
    external = is_external(n)
    fill = EXTERNAL_FILL if external else PAPER
    if external and state in PLAIN_STATES:
        color, dash = SOFT, "3,3"
    out = []
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    out.append(f'<rect x="{cx:.1f}" y="{cy:.1f}" width="{cw:.1f}" height="{ch:.1f}" rx="4" fill="{fill}" stroke="{color}" stroke-width="{sw}"{dash_attr}/>')
    icon_path, cat_color, tag = icon_for(n)
    ix, iy, _, _ = icon_box((cx, cy, cw, ch))
    icon = icon_set.inner(icon_path) if icon_path else None
    if icon:
        body, iw, ih = icon
        out.append(f'<g transform="translate({ix:.1f},{iy:.1f}) scale({ICON / iw:.4f})" aria-hidden="true">{body}</g>')
    else:
        out.append(f'<rect x="{ix:.1f}" y="{iy:.1f}" width="{ICON}" height="{ICON}" rx="4" fill="{cat_color}"/>'
                   f'<text x="{ix + ICON / 2:.1f}" y="{iy + ICON / 2 + 3:.1f}" font-size="{min(9.5, round((ICON - 4) / (0.6 * max(1, len(tag))), 1))}" font-weight="700" fill="{PAPER}" text-anchor="middle" font-family="{MONO}">{esc(tag)}</text>')
    label, detail, truncated = node_lines(n)
    if truncated:
        notes.append(f"node {n['id']}: text shortened to {MAX_LABEL_LINES}+{MAX_DETAIL_LINES} lines")
    tx, ty = cx + TEXT_X, cy + CARD_PAD + 11
    for line in label:
        out.append(f'<text x="{tx:.1f}" y="{ty:.1f}" font-size="{LABEL_SIZE}" font-weight="600" fill="{INK}">{esc(line)}</text>'); ty += LABEL_LH
    ty += 1 - (LABEL_LH - NODE_DETAIL_LH) if detail else 0
    for line in detail:
        out.append(f'<text x="{tx:.1f}" y="{ty:.1f}" font-size="{NODE_DETAIL_SIZE}" fill="{MUTED}" font-family="{MONO}">{esc(line)}</text>'); ty += NODE_DETAIL_LH
    rid = id_line(n)
    if rid:
        out.append(f'<text x="{tx:.1f}" y="{ty + (0 if detail else 1):.1f}" font-size="{ID_SIZE}" fill="{SOFT}" font-family="{MONO}">{esc(rid)}</text>'); ty += ID_LH
    right = cx + cw - 6
    if n.get("spof"):
        out.append(f'<rect x="{x + 0.5:.1f}" y="{y + 0.5:.1f}" width="{cw + 2 * mx - 1:.1f}" height="{ch + 2 * my - 1:.1f}" rx="6" fill="none" stroke="{RED}" stroke-width="1.2" stroke-dasharray="4,3"/>')
        tw = text_width("SPOF", 7.5, True, mono=True) + 10
        out.append(f'<rect x="{x + w - tw - 8:.1f}" y="{y - 6:.1f}" width="{tw:.1f}" height="12" rx="2" fill="{PAPER}" stroke="{RED}" stroke-width="0.9"/>'
                   f'<text x="{x + w - tw / 2 - 8:.1f}" y="{y + 2.8:.1f}" font-size="7.5" font-weight="700" fill="{RED}" text-anchor="middle" font-family="{MONO}">SPOF</text>')
        right = x + w - tw - 14
        cap_y = y + ch + 2 * my + CAPTION_SIZE + 2
        for line in caption:
            out.append(f'<text x="{x + 2:.1f}" y="{cap_y:.1f}" font-size="{CAPTION_SIZE}" font-style="italic" fill="{RED}">{esc(line)}</text>'); cap_y += CAPTION_LH
    if state in STATE_TAGS:
        tag_svg, _ = state_tag(right, cy, say(STATE_TAGS[state]), STATES.get(state, STATES["observed"])[0])
        out.append(tag_svg)
    return out, (tx, ty)


def draw_view(view, dx, dy, icon_set, say, notes, drawn=None, all_nodes=None):
    """SVG fragments of one laid-out drawing, shifted by (dx, dy): groups, connectors, nodes, then edge labels on top.
    `drawn` holds the ids an earlier view already carries: a repeat (the region around every view, the second chip of a
    connector between views) is marked data-*-repeat, so each graph id appears once as data-*-id, as the audit expects."""
    drawn = set() if drawn is None else drawn

    def ident(kind, iid):
        key = f"{kind}:{iid}"
        if key in drawn:
            return f'data-{kind}-repeat="{esc(iid)}"'
        drawn.add(key)
        return f'data-{kind}-id="{esc(iid)}"'

    graph, boxes, routes, labels = view["graph"], view["boxes"], view["routes"], view["labels"]
    groups = {g["id"]: g for g in graph.get("groups", [])}
    nodes_by_id, badge_edges = view["nodes"], view["badge_edges"]
    names = {**(all_nodes or {}), **nodes_by_id, **{gid: {"label": g.get("title") or g.get("label")} for gid, g in groups.items() if gid.startswith("~")}}
    carried = graph.get("carried", {})
    out, top = [], []
    for gid in draw_order(groups):
        g = groups[gid]
        x, y, w, h = boxes[gid]
        x += dx; y += dy
        kind, (color, dash, badge, legend) = zone_style(g)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        if kind == "category":
            out.append(f'<g data-category="{esc(g.get("category") or "")}"><text x="{x:.1f}" y="{y + 13:.1f}" font-size="{HEADING_SIZE}" font-weight="700" fill="{MUTED}" '
                       f'font-family="{MONO}" letter-spacing="1.2">{esc(heading_text(g))}</text></g>')
            continue
        if kind in WRAP_KINDS:
            opener = "".join(f'<g {ident("edge", e["id"])} data-drawn-as="{esc(kind)}"><title>{esc(edge_title(e, names))}</title>' for e in carried.get(gid, []))
            state = g.get("state") or "observed"
            if g.get("wraps"):
                marker = f'{ident("node", g["wraps"])} data-state="{esc(state)}" data-kind="{esc(kind)}"'
            else:
                marker = f'data-frame-for="{esc(g.get("frame_for") or "")}" data-kind="{esc(kind)}"'
            title = g.get("title") or g.get("label") or ""
            out.append(f'{opener}<g {marker}><title>{esc(title)}</title><rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="4" fill="none" stroke="{color}" stroke-width="1"{dash_attr}/>')
            label_x = x + 6
            icon = icon_set.inner(f"group/{badge}") if badge else None
            if icon:
                body, bw, _ = icon
                out.append(f'<g transform="translate({x:.1f},{y:.1f}) scale({16 / bw:.4f})" aria-hidden="true">{body}</g>')
                label_x = x + 22
            room = x + w - label_x - 6
            one = wrap_title_lines(g, w) == 1
            line = fit_line(g.get("label", ""), WRAP_LABEL_SIZE, room, True)
            if line:
                out.append(f'<text x="{label_x:.1f}" y="{y + 13:.1f}" font-size="{WRAP_LABEL_SIZE}" font-weight="700" fill="{color}">{esc(line)}</text>')
            if g.get("detail"):
                if one:
                    ox = label_x + text_width(line, WRAP_LABEL_SIZE, True) + 8
                    out.append(f'<text x="{ox:.1f}" y="{y + 13:.1f}" font-size="{ID_SIZE}" fill="{TEXT_2}" font-family="{MONO}">{esc(fit_line(g["detail"], ID_SIZE, x + w - ox - 6, mono=True))}</text>')
                else:
                    out.append(f'<text x="{label_x:.1f}" y="{y + 26:.1f}" font-size="{ID_SIZE}" fill="{TEXT_2}" font-family="{MONO}">{esc(fit_line(g["detail"], ID_SIZE, room, mono=True))}</text>')
            if state in STATE_TAGS:
                tag_svg, _ = state_tag(x + w - 6, y, say(STATE_TAGS[state]), STATES.get(state, STATES["observed"])[0])
                out.append(tag_svg)
            out.append("</g>" + "</g>" * len(carried.get(gid, [])))
            continue
        fill = FILLS.get(kind)
        fill_attr = f' fill="{fill}"' if fill else ' fill="none"'
        out.append(f'<g {ident("group", gid)} data-kind="{esc(kind)}"><rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" stroke="{color}" stroke-width="1"{dash_attr}{fill_attr}/>')
        label_x = x + 8
        icon = icon_set.inner(f"group/{badge}") if badge else None
        if icon:
            body, bw, bh = icon
            out.append(f'<g transform="translate({x:.1f},{y:.1f}) scale({24 / bw:.4f})" aria-hidden="true">{body}</g>')
            label_x = x + 32
        elif badge:
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="24" height="24" fill="{color}"/>')
            label_x = x + 32
        lines, truncated = group_title(g, w)
        if truncated:
            notes.append(f"group {gid}: label shortened to fit {w:.0f}px")
        for k, line in enumerate(lines):
            out.append(f'<text x="{label_x:.1f}" y="{y + 16.5 + k * TITLE_LH:.1f}" font-size="{GROUP_LABEL_SIZE}" font-weight="600" fill="{INK}">{esc(line)}</text>')
        out.append("</g>")
    out.append(f'<g transform="translate({dx:.1f},{dy:.1f})" fill="none">')
    edge_states, missing_routes = set(), []
    hops = crossing_hops(graph, routes, badge_edges)
    colors = {}
    for e in graph["edges"]:
        if e in badge_edges:
            continue
        if e["id"] not in routes:
            missing_routes.append(e["id"]); continue
        pts, _ = routes[e["id"]]
        state = e.get("state") or "observed_configuration"
        color, dash, marker = edge_style(e)
        colors[e["id"]] = color
        edge_states.add(state if state in EDGE_STATES else "observed_configuration")
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(f'<g {ident("edge", e.get("repeat_of") or e["id"])}><title>{esc(edge_title(e, names))}</title><path d="{points_to_path(pts, hops=hops.get(e["id"]))}" stroke="{color}" stroke-width="1.2"{dash_attr} stroke-linejoin="round" marker-end="url(#@@SLUG@@-{marker})"/></g>')
    out.append("</g>")
    top.append(f'<g transform="translate({dx:.1f},{dy:.1f})">')
    for eid, spot in labels.items():
        if "lines" in spot:
            bx, by, bw, bh = spot["box"]
            color = colors.get(eid, TEXT_2)
            top.append(f'<g data-label-for="{esc(eid)}"><rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="2" fill="{PAPER}" fill-opacity="0.92"/>')
            for k, line in enumerate(spot["lines"]):
                top.append(f'<text x="{bx + bw / 2:.1f}" y="{by + 8.8 + k * EDGE_LABEL_LH:.1f}" font-size="{EDGE_LABEL_SIZE}" font-weight="600" fill="{color if color != MUTED else TEXT_2}" '
                           f'text-anchor="middle" font-family="{MONO}" letter-spacing="{LABEL_SPACING}">{esc(line)}</text>')
            top.append("</g>")
        else:
            cx, cy = spot["center"]
            top.append(f'<g data-label-for="{esc(eid)}"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{INK}" stroke="{PAPER}" stroke-width="1.5"/>'
                       f'<text x="{cx:.1f}" y="{cy + 3.5:.1f}" font-size="9" font-weight="700" fill="{PAPER}" text-anchor="middle" font-family="{MONO}">{spot["marker"]}</text></g>')
    top.append("</g>")
    states, marks = set(), set()
    links = graph.get("links", {})
    counts = node_counts(graph, view["badge_ids"])
    for n in graph["nodes"]:
        x, y, w, h = boxes[n["id"]]
        x += dx; y += dy
        state = n.get("state") or "observed"
        states.add(state if state in STATES else "observed")
        if n.get("spof"):
            marks.add("spof")
        if is_external(n):
            marks.add("external")
        if "×" in str(n.get("label") or ""):
            marks.add("aggregate")
        parts = node_parts(n, *counts[n["id"]])
        title_text = " ".join(filter(None, [n.get("label"), n.get("detail"), n.get("spof")]))
        spof_attr = ' data-spof="true"' if n.get("spof") else ""
        out.append(f'<g data-node-id="{esc(n["id"])}" data-state="{esc(state)}"{spof_attr}><title>{esc(title_text)}</title>')
        card, (tx, ty) = draw_card(n, (x, y, w, h), parts, icon_set, say, notes)
        out += card
        mine = [e for e in badge_edges if e["source"] == n["id"]]
        my_links = links.get(n["id"], [])
        chip_x = tx
        chip_y = ty - 8
        for e in mine:
            target = nodes_by_id.get(e["target"]) or {}
            _, chip_color, chip_tag = icon_for(target)
            cw = text_width(chip_tag, 7.5, True, mono=True) + 10
            out.append(f'<g {ident("edge", e["id"])}><title>{esc(edge_title(e, names))}</title>'
                       f'<rect x="{chip_x:.1f}" y="{chip_y:.1f}" width="{cw:.1f}" height="11" rx="2" fill="{chip_color}" fill-opacity="0.12" stroke="{chip_color}" stroke-width="0.8"/>'
                       f'<text x="{chip_x + cw / 2:.1f}" y="{chip_y + 8.2:.1f}" font-size="7.5" font-weight="700" fill="{chip_color}" text-anchor="middle" font-family="{MONO}">{esc(chip_tag)}</text></g>')
            chip_x += cw + 4
        for k, link in enumerate(my_links):
            out.append(link_chip(link, x + 4, y + h - LINK_ROW * (len(my_links) - k) + 2, w - 8, names, say, ident))
            edge_states.add(link["edge"].get("state") if link["edge"].get("state") in EDGE_STATES else "observed_configuration")
        out.append("</g>")
    kinds = [zone_style(groups[gid]) for gid in groups]
    return out, top, states, edge_states, kinds, missing_routes, marks


def link_chip(link, x, y, w, names, say, ident):
    """A connector to a component of another view, as a pill under the component: the direction ("→" to it, "←" from
    it), the other component's name (shortened to fit) and its view. The full text is in the <title>."""
    e, far = link["edge"], names.get(link["far"]) or {}
    color, dash, _ = EDGE_STATES.get(e.get("state") or "observed_configuration", EDGE_STATES["observed_configuration"])
    arrow = "→" if link["dir"] == "out" else "←"
    where = f"{NBSP}· {say('View')} {link['view']}"
    name = fit_line(far.get("label") or link["far"], 9, w - 30 - text_width(where, 9, True))
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<g {ident("edge", e["id"])} data-view-link="{link["view"]}"><title>{esc(edge_title(e, names))} ({esc(say("View"))} {link["view"]})</title>'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="19" rx="9.5" fill="{PAPER}" stroke="{color}" stroke-width="1"{dash_attr}/>'
            f'<text x="{x + 11:.1f}" y="{y + 13.5:.1f}" font-size="11" font-weight="700" fill="{color}" text-anchor="middle">{arrow}</text>'
            f'<text x="{x + 21:.1f}" y="{y + 13:.1f}" font-size="9" fill="{INK}">{esc(name)}<tspan fill="{TEXT_2}" font-weight="600">{esc(where)}</tspan></text></g>')


def view_checks(view):
    """Geometry QA of one laid-out drawing (see render)."""
    graph, boxes, routes, labels, headers, badge_edges = view["graph"], view["boxes"], view["routes"], view["labels"], view["headers"], view["badge_edges"]
    outside, overlaps, loose = [], [], []
    for n in graph["nodes"]:
        x, y, w, h = boxes[n["id"]]
        if n.get("group"):
            gx, gy, gw, gh = boxes[n["group"]]
            if not (gx - 1 <= x and gy - 1 <= y and x + w <= gx + gw + 1 and y + h <= gy + gh + 1):
                outside.append(n["id"])
    nodes = graph["nodes"]
    for i in range(len(nodes)):
        ax, ay, aw, ah = boxes[nodes[i]["id"]]
        for j in range(i + 1, len(nodes)):
            bx, by, bw, bh = boxes[nodes[j]["id"]]
            if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                overlaps.append([nodes[i]["id"], nodes[j]["id"]])
    for e in graph["edges"]:
        if e in badge_edges or e["id"] not in routes:
            continue
        pts = routes[e["id"]][0]

        def touches(pt, box, tol=1):
            x, y, w, h = box
            return x - tol <= pt[0] <= x + w + tol and y - tol <= pt[1] <= y + h + tol
        if not (touches(pts[0], boxes[e["source"]]) and touches(pts[-1], boxes[e["target"]])):
            loose.append(e["id"])
    node_boxes_all = [boxes[n["id"]] for n in graph["nodes"]]
    label_boxes = [(eid, sp["box"] if "box" in sp else (sp["center"][0] - 8, sp["center"][1] - 8, 16, 16)) for eid, sp in labels.items()]
    covered = [eid for eid, b in label_boxes if any(boxes_meet(b, nb, 1) for nb in node_boxes_all) or any(boxes_meet(b, hb, 0) for hb in headers)]
    clashing = sorted({eid for i, (eid, b) in enumerate(label_boxes) for other, c in label_boxes[i + 1:] if boxes_meet(b, c, 0)})
    through_titles = sorted({e["id"] for e in graph["edges"] if e["id"] in routes and e not in badge_edges
                             for a, b in zip(routes[e["id"]][0], routes[e["id"]][0][1:]) for hb in headers if segment_hits((hb[0] + 2, hb[1] + 4, hb[2] - 4, hb[3] - 8), a, b)})
    # a connector that runs through another node's cell (its icon or its text) would hide it
    through_nodes = sorted({e["id"] for e in graph["edges"] if e["id"] in routes and e not in badge_edges
                            for a, b in zip(routes[e["id"]][0], routes[e["id"]][0][1:])
                            for n in graph["nodes"] if n["id"] not in {e["source"], e["target"]}
                            and segment_hits((boxes[n["id"]][0] + 2, boxes[n["id"]][1] + 2, boxes[n["id"]][2] - 4, boxes[n["id"]][3] - 4), a, b)})
    return {"outside": outside, "overlaps": overlaps, "loose": loose, "covered": covered, "clashing": clashing, "through_titles": through_titles,
            "through_nodes": through_nodes, "straight": view["straight"]}


def readability(views, width, height):
    """How easy the connectors are to follow: proper crossings between connectors, collinear overlaps, bends, total and
    longest connector length (the longest as a share of the drawing's diagonal), the drawing size, and how many
    connectors became numbered markers or chips to another view."""
    crossings = overlaps = bends = count = 0
    total = longest = 0.0
    for view in views:
        segs = []
        for eid, (pts, _) in view["routes"].items():
            if eid in view.get("badge_ids", ()):
                continue
            count += 1
            bends += max(0, len(pts) - 2)
            length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(pts, pts[1:]))
            total += length; longest = max(longest, length)
            segs.append([(a, b) for a, b in zip(pts, pts[1:]) if abs(a[0] - b[0]) + abs(a[1] - b[1]) > 0.5])
        for i in range(len(segs)):
            for j in range(i + 1, len(segs)):
                for a, b in segs[i]:
                    for c, d in segs[j]:
                        kind = segment_relation(a, b, c, d)
                        crossings += kind == "cross"; overlaps += kind == "overlap"
    diagonal = (width ** 2 + height ** 2) ** 0.5 or 1
    return {"connectors": count, "crossings": crossings, "overlaps": overlaps, "bends": bends,
            "bends_per_connector": round(bends / count, 2) if count else 0, "length": round(total),
            "longest_share_of_diagonal": round(longest / diagonal, 3), "width": round(width), "height": round(height),
            "numbered_labels": sum(len(v.get("keyed", [])) for v in views),
            "view_links": sum(len(v["graph"].get("links", {}).get(n, [])) for v in views for n in v["graph"].get("links", {}))}


def segment_relation(a, b, c, d, tol=0.5):
    """'cross' when two orthogonal segments cross inside both, 'overlap' when they run on the same line for more than a
    pixel, else None. Touching at an end (two connectors leaving one port) is neither."""
    ah, ch = abs(a[1] - b[1]) < tol, abs(c[1] - d[1]) < tol
    if ah != ch:
        (h1, h2), (v1, v2) = ((a, b), (c, d)) if ah else ((c, d), (a, b))
        x, y = v1[0], h1[1]
        return "cross" if (min(h1[0], h2[0]) + tol < x < max(h1[0], h2[0]) - tol and min(v1[1], v2[1]) + tol < y < max(v1[1], v2[1]) - tol) else None
    if ah and abs(a[1] - c[1]) < tol:
        lo, hi = max(min(a[0], b[0]), min(c[0], d[0])), min(max(a[0], b[0]), max(c[0], d[0]))
        return "overlap" if hi - lo > 1 else None
    if not ah and abs(a[0] - c[0]) < tol:
        lo, hi = max(min(a[1], b[1]), min(c[1], d[1])), min(max(a[1], b[1]), max(c[1], d[1]))
        return "overlap" if hi - lo > 1 else None
    return None


def legend_strip(items, x, y, width, heading):
    """The legend as a strip under a hairline: the LEGEND label, then entries (swatch builder, swatch width, text) left
    to right, wrapping into rows of 20 px. Returns (fragments, height)."""
    out = [f'<text x="{x}" y="{y:.1f}" font-size="9" font-weight="700" fill="{MUTED}" font-family="{MONO}" letter-spacing="1.6">{esc(heading)}</text>']
    start = x + max(64, text_width(heading, 9, mono=True, spacing=1.6) + 16)
    cx, cy = start, y
    for swatch, sw, text in items:
        item_w = sw + 8 + text_width(text, 10)
        if cx > start and cx + item_w > x + width:
            cx, cy = start, cy + 20
        out.append(swatch(cx, cy))
        out.append(f'<text x="{cx + sw + 8:.1f}" y="{cy:.1f}" font-size="10" fill="{TEXT_2}">{esc(text)}</text>')
        cx += item_w + 24
    return out, (cy - y) + 20


def legend_items(views, states, edge_states, kinds_seen, marks, say):
    """What the drawing shows, explained once: connector styles, card states, the marks drawn on cards (single point of
    failure, aggregate, external), the containers that are not self-titled zones, and the chips."""
    items = []
    for s in sorted(edge_states, key=lambda s: list(EDGE_STATES).index(s)):
        color, dash, text = EDGE_STATES[s]
        marker = MARKERS.get(color, "arrow")
        items.append((lambda lx, ly, c=color, d=dash, m=marker: f'<line x1="{lx}" y1="{ly - 3.5:.1f}" x2="{lx + 26}" y2="{ly - 3.5:.1f}" stroke="{c}" stroke-width="1.2"'
                      + (f' stroke-dasharray="{d}"' if d else "") + f' marker-end="url(#@@SLUG@@-{m})"/>', 28, say(text)))
    for s in sorted(states, key=lambda s: list(STATES).index(s)):
        color, dash, sw, text = STATES[s]
        if s in PLAIN_STATES | TAG_ONLY:
            color, dash, sw = CARD_LINE, None, 1
        swatch = (lambda lx, ly, c=color, d=dash, w=sw: f'<rect x="{lx}" y="{ly - 10:.1f}" width="26" height="13" rx="3" fill="{PAPER}" stroke="{c}" stroke-width="{w}"'
                  + (f' stroke-dasharray="{d}"' if d else "") + "/>")
        if s in STATE_TAGS:
            tag_color = STATES[s][0]
            swatch = (lambda lx, ly, base=swatch, tc=tag_color: base(lx, ly) + f'<rect x="{lx + 15}" y="{ly - 13:.1f}" width="13" height="6" rx="1.5" fill="{tc}"/>')
        items.append((swatch, 28, say(text)))
    if "spof" in marks:
        items.append((lambda lx, ly: f'<rect x="{lx + 3}" y="{ly - 9:.1f}" width="20" height="10" rx="2" fill="{PAPER}" stroke="{CARD_LINE}" stroke-width="1"/>'
                      f'<rect x="{lx}" y="{ly - 12:.1f}" width="26" height="16" rx="4" fill="none" stroke="{RED}" stroke-width="1.2" stroke-dasharray="4,3"/>', 28, say(SPOF_LEGEND)))
    if "aggregate" in marks:
        items.append((lambda lx, ly: f'<rect x="{lx}" y="{ly - 10:.1f}" width="26" height="13" rx="3" fill="{PAPER}" stroke="{CARD_LINE}" stroke-width="1"/>'
                      f'<text x="{lx + 13}" y="{ly - 0.5:.1f}" font-size="8.5" font-weight="700" fill="{INK}" text-anchor="middle">×N</text>', 28, say(AGGREGATE_LEGEND)))
    if "external" in marks:
        items.append((lambda lx, ly: f'<rect x="{lx}" y="{ly - 10:.1f}" width="26" height="13" rx="3" fill="{EXTERNAL_FILL}" stroke="{SOFT}" stroke-width="1" stroke-dasharray="3,3"/>',
                      28, say(EXTERNAL_LEGEND)))
    for kind, (color, dash, badge, text) in kinds_seen:
        if kind in SELF_TITLED:
            continue
        fill = FILLS.get(kind)
        text = SUBNET_LEGEND.get(kind) or (SPAN_LEGEND if kind == "subnet-span" else text)
        items.append((lambda lx, ly, c=color, d=dash, f=fill, r=3 if kind in WRAP_KINDS else 0: f'<rect x="{lx}" y="{ly - 10:.1f}" width="26" height="13" rx="{r}" fill="{f or "none"}" stroke="{c}" stroke-width="1.2"'
                      + (f' stroke-dasharray="{d}"' if d else "") + "/>", 28, say(text)))
    if any(v["badge_edges"] for v in views):
        items.append((lambda lx, ly: f'<rect x="{lx + 2}" y="{ly - 9:.1f}" width="22" height="11" rx="2" fill="{MUTED}" fill-opacity="0.12" stroke="{MUTED}" stroke-width="0.8"/>'
                      f'<text x="{lx + 13}" y="{ly - 0.8:.1f}" font-size="7.5" font-weight="700" fill="{MUTED}" text-anchor="middle" font-family="{MONO}">RT</text>', 28, say(CHIP_LEGEND)))
    if any(v["graph"].get("links") for v in views):
        items.append((lambda lx, ly: f'<rect x="{lx}" y="{ly - 10:.1f}" width="26" height="13" rx="6.5" fill="{PAPER}" stroke="{MUTED}" stroke-width="1"/>'
                      f'<text x="{lx + 13}" y="{ly:.1f}" font-size="9" font-weight="700" fill="{MUTED}" text-anchor="middle">→</text>', 28, say(LINK_LEGEND)))
    return items


REGION_CODE = re.compile(r"\b[a-z]{2}(?:-gov)?-[a-z]+-\d\b")


def default_eyebrow(graph, states, say):
    """The line over the title when the graph carries none: current or proposed state, and the regions drawn."""
    regions = []
    for g in graph.get("groups", []):
        if (g.get("kind") or "") == "region":
            found = REGION_CODE.search(str(g.get("region") or g["id"])) or REGION_CODE.search(str(g.get("label") or ""))
            if found and found.group(0) not in regions:
                regions.append(found.group(0))
    word = "Proposed state" if states & {"proposed", "changed", "removal_candidate"} else "Current state"
    return " · ".join([say(word)] + regions)


def view_page(view, index, total, parts, ctx):
    """One view as a standalone SVG, PAGE_W wide (wider only when its drawing cannot fit): the header (eyebrow, title,
    subtitle), the view heading when there are several views, the drawing, and the legend and numbered connections of
    what this view shows. `parts` is draw_view's result; returns (svg, width, height)."""
    out, top, states, edge_states, found, _, marks = parts
    kinds = []
    for kind, style in found:  # one legend line per kind of container, however many this view draws
        if kind not in [k for k, _ in kinds]:
            kinds.append((kind, style))
    say, heading, subtitle, note, eyebrow, slug, language = (ctx[k] for k in ("say", "heading", "subtitle", "note", "eyebrow", "slug", "language"))
    x0, y0, x1, y1 = view["extent"]
    width = max(PAGE_W, snap(x1 - x0 + 2 * MARGIN))
    head_h = 62 + (18 if subtitle else 0)
    y = head_h + 12
    band = ""
    if total > 1:
        band = (f'<text x="{MARGIN}" y="{y + 14:.1f}" font-size="14" font-weight="700" fill="{INK}">{esc(view["graph"].get("heading") or "")}</text>'
                f'<line x1="{MARGIN}" y1="{y + 22:.1f}" x2="{width - MARGIN:.1f}" y2="{y + 22:.1f}" stroke="#D5DBDB" stroke-width="1"/>')
        y += PART_HEAD
    y += y1 - y0
    items = legend_items([view], states, edge_states, kinds, marks, say)
    legend = [f'<line x1="{MARGIN}" y1="{y + 16:.1f}" x2="{width - MARGIN:.1f}" y2="{y + 16:.1f}" stroke="{RULE}" stroke-width="0.8"/>']
    block, block_h = legend_strip(items, MARGIN, y + 36, width - 2 * MARGIN, say("Legend").upper())
    legend += block
    y_cursor = y + 36 + block_h
    if view["keyed"]:
        y_cursor += 6
        legend.append(f'<text x="{MARGIN}" y="{y_cursor:.1f}" font-size="9" font-weight="700" fill="{MUTED}" font-family="{MONO}" letter-spacing="1.6">{esc(say("Connections").upper())}</text>')
        y_cursor += 16
        for number, text in view["keyed"]:
            lines, _ = wrap(text, 10, max(400, width - 2 * MARGIN - 40), 3)
            legend.append(f'<circle cx="{MARGIN + 8}" cy="{y_cursor - 3.5:.1f}" r="7" fill="{INK}"/><text x="{MARGIN + 8}" y="{y_cursor - 0.5:.1f}" font-size="8.5" font-weight="700" fill="{PAPER}" text-anchor="middle" font-family="{MONO}">{number}</text>')
            for k, line in enumerate(lines):
                legend.append(f'<text x="{MARGIN + 22}" y="{y_cursor + k * 13:.1f}" font-size="10" fill="{TEXT_2}">{esc(line)}</text>')
            y_cursor += 13 * len(lines) + 4
    if note and subtitle and subtitle != note:
        legend.append(f'<text x="{MARGIN}" y="{y_cursor + 6:.1f}" font-size="10" fill="{MUTED}">{esc(say(note))}</text>')
        y_cursor += 18
    height = y_cursor + MARGIN
    head = (f'<text x="{MARGIN}" y="26" font-size="9.5" font-weight="600" fill="{MUTED}" font-family="{MONO}" letter-spacing="1.4">{esc(fit_line(eyebrow.upper(), 9.5, width - 2 * MARGIN, mono=True, spacing=1.4))}</text>'
            f'<text x="{MARGIN}" y="52" font-size="20" font-weight="700" fill="{INK}">{esc(heading)}</text>'
            + (f'<text x="{MARGIN}" y="70" font-size="11" fill="{MUTED}">{esc(fit_line(say(subtitle) if subtitle == note else subtitle, 11, width - 2 * MARGIN))}</text>' if subtitle else ""))
    page = slug if total == 1 else f"{slug}-v{index + 1}"
    defs = ('<defs>' + "".join(
        f'<marker id="{page}-{mid}" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto" markerUnits="userSpaceOnUse">'
        f'<polygon points="0 0, 8 3, 0 6" fill="{fill}"/></marker>' for fill, mid in MARKERS.items()) + '</defs>')
    body = f'{head}{band}{"".join(out)}{"".join(top)}{"".join(legend)}'.replace("@@SLUG@@", page)
    if view["graph"].get("is_overview"):  # the overview's cards are not graph components: the audit counts each of those once
        body = re.sub(r'\bdata-(node|group|edge)-(id|repeat)=', r'data-overview-\1-\2=', body)
    name = view["graph"].get("heading") or heading
    where = f' data-view="{index + 1}" data-chip="{esc(view["graph"].get("chip") or name)}"' if total > 1 else f' data-views="1"'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" viewBox="0 0 {width:.0f} {height:.0f}" role="img" lang="{esc(language)}" '
           f'aria-labelledby="{page}-title {page}-desc" data-renderer="aws_diagram"{where}>'
           f'<title id="{page}-title">{esc(heading if total == 1 else heading + " · " + name)}</title><desc id="{page}-desc">{esc(subtitle or heading)}</desc>{defs}'
           f'<rect width="100%" height="100%" fill="{PAPER}"/><g font-family="{SANS}">{body}</g></svg>')
    return svg, width, height


def stack_views(pages, heading, subtitle, slug, language):
    """The .aws.svg file of a drawing with several views: the views one under another, each a nested <svg> between
    <!--view:N--> markers so the report can show them one at a time (report_kit.diagram_views)."""
    width = max(w for _, w, _ in pages)
    y, inner = 0, []
    for k, (svg, _, h) in enumerate(pages, 1):
        inner.append(f'<!--view:{k}-->' + svg.replace("<svg ", f'<svg x="0" y="{y:.0f}" ', 1) + f'<!--/view:{k}-->')
        y += h + VIEW_GAP
    height = y - VIEW_GAP
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" viewBox="0 0 {width:.0f} {height:.0f}" role="img" lang="{esc(language)}" '
            f'aria-labelledby="{slug}-title {slug}-desc" data-renderer="aws_diagram" data-views="{len(pages)}">'
            f'<title id="{slug}-title">{esc(heading)}</title><desc id="{slug}-desc">{esc(subtitle or heading)}</desc>'
            f'<rect width="100%" height="100%" fill="{PAPER}"/>{"".join(inner)}</svg>\n'), width, height


def render(graph, output, name, title=None, note=None, icons=None, language="en", words=None):
    """Write <name>.aws.svg, <name>.aws.html, <name>.render.json and diagram-qa.json; return the QA record. `words` maps
    the renderer's own English words (legend lines, state tags) to the drawing's language. Every view is laid out for
    the report's width (PAGE_W, shown at 1:1). A graph that does not fit one drawing is drawn as views (plan_views):
    one per VPC, then the services; a graph with a network overview (diagram.py) starts with it. The .aws.svg file
    stacks the views; the report shows one at a time."""
    say = (lambda text: (words or {}).get(text, text))
    output.mkdir(parents=True, exist_ok=True)
    nodes_by_id = {n["id"]: n for n in graph["nodes"]}
    badge_ids = {e["id"] for e in graph["edges"] if is_badge_edge(e, nodes_by_id)}
    overview = graph.get("overview") if isinstance(graph.get("overview"), dict) and len(graph["overview"].get("nodes") or []) >= 2 else None
    plan = plan_views(graph, badge_ids)
    graphs = []
    if overview:
        graphs.append(dict(overview, heading=f"{say('View')} 1: {say('Network overview')}", chip=say("Network overview"), is_overview=True))
    offset = len(graphs)
    if plan:
        units, owner = plan
        graphs += [view_graph(graph, units, owner, i, offset, badge_ids, say) for i in range(len(units))]
    else:
        main = {k: v for k, v in graph.items() if k != "overview"}
        if graphs:
            main.update(heading=f"{say('View')} 2: {say('Architecture')}", chip=say("Architecture"))
        graphs.append(main)
    views, first = [], 1
    for g in graphs:
        view = layout_view(g, first, say)
        first += len(view["keyed"])
        views.append(view)
    qa = {"status": "pass", "checks": {}, "notes": []}
    icon_set = IconSet(icons)
    heading = say(title or graph.get("title") or "Architecture")
    subtitle = graph.get("subtitle") or note or ""
    drawn, drawn_parts, states, missing_routes, keyed = set(), [], set(), [], []
    for i, view in enumerate(views):
        x0, y0 = view["extent"][:2]
        dy = 62 + (18 if subtitle else 0) + 12 + (PART_HEAD if len(views) > 1 else 0)
        own = view["graph"].get("is_overview")
        parts = draw_view(view, MARGIN - x0, dy - y0, icon_set, say, qa["notes"], set() if own else drawn,
                          {n["id"]: n for n in view["graph"]["nodes"]} if own else nodes_by_id)
        drawn_parts.append(parts)
        states |= parts[2]; missing_routes += parts[5]; keyed += view["keyed"]
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") + "-" + hashlib.sha1(heading.encode("utf-8")).hexdigest()[:6]
    ctx = {"say": say, "heading": heading, "subtitle": subtitle, "note": note, "eyebrow": graph.get("eyebrow") or default_eyebrow(graph, states, say),
           "slug": slug, "language": language}
    pages = [view_page(view, i, len(views), parts, ctx) for i, (view, parts) in enumerate(zip(views, drawn_parts))]
    if len(pages) == 1:
        svg, width, height = pages[0][0] + "\n", pages[0][1], pages[0][2]
    else:
        svg, width, height = stack_views(pages, heading, subtitle, slug, language)
    # Geometry QA per view: nodes inside their group, no node overlap, connectors end at their nodes and never run through
    # another node, labels clear of nodes, titles and each other.
    merged = {}
    for view in views:
        for key, value in view_checks(view).items():
            merged.setdefault(key, []).extend(value)
    wide = [p[1] for p in pages if p[1] > PAGE_W]
    qa["checks"] = {"nodes_inside_their_group": {"status": "pass" if not merged["outside"] else "fail", "outside": merged["outside"]},
                    "labels_clear": {"status": "pass" if not (merged["covered"] or merged["clashing"]) else "fail", "over_nodes_or_titles": merged["covered"],
                                     "over_each_other": merged["clashing"], "numbered": [n for n, _ in keyed]},
                    "group_titles_clear": {"status": "pass" if not merged["through_titles"] else "fail", "crossed_by": sorted(set(merged["through_titles"]))},
                    "connectors_clear_of_nodes": {"status": "pass" if not merged["through_nodes"] else "fail", "through": sorted(set(merged["through_nodes"]))},
                    "readable_width": {"status": "pass" if not wide else "warn", "width": round(width), "page_width": PAGE_W, "wider_views": wide,
                                       "note": f"every view is laid out for the report's {PAGE_W} px column and shown at 1:1; a wider view is shown smaller"},
                    "no_node_overlap": {"status": "pass" if not merged["overlaps"] else "fail", "overlaps": merged["overlaps"][:20]},
                    "edges_end_at_their_nodes": {"status": "pass" if not (merged["loose"] or missing_routes) else "fail", "loose": merged["loose"], "not_routed": missing_routes},
                    "connectors_avoid_nodes": {"status": "pass" if not merged["straight"] else "fail", "drawn_straight": merged["straight"]},
                    "labels_fit": {"status": "pass", "shortened": [n for n in qa["notes"]]},
                    "views": {"count": len(views), "headings": [v["graph"].get("heading") for v in views] if len(views) > 1 else [],
                              "overview": bool(overview),
                              "note": f"more than {SPLIT_NODES} components or a drawing taller than {SPLIT_H} px at {PAGE_W} px is drawn as views: one per VPC, then the services"},
                    "icons": {"source": str(icon_set.root) if icon_set.root else None,
                              "status": "official" if icon_set.root else "service_tags",
                              "nodes_without_icon": [n["id"] for n in graph["nodes"] if not (icon_for(n)[0] and icon_set.inner(icon_for(n)[0]))]}}
    if (merged["outside"] or merged["overlaps"] or merged["loose"] or missing_routes or merged["straight"] or merged["covered"] or merged["clashing"]
            or merged["through_nodes"] or merged["through_titles"]):
        qa["status"] = "fail"
    qa["readability"] = readability(views, width, height)
    qa["size"] = {"width": round(width), "height": round(height), "nodes": len(graph["nodes"]), "groups": len(graph.get("groups", [])), "edges": len(graph["edges"]),
                  "badge_edges": len(badge_ids), "views": len(views)}
    qa["files"] = {"svg": f"{name}.aws.svg", "html": f"{name}.aws.html", "render": f"{name}.render.json"}
    (output / f"{name}.aws.svg").write_text(svg, encoding="utf-8")
    # The exact inputs of this drawing, so a report in another language can redraw it from translated labels instead of
    # translating wrapped line fragments (localize_artifacts.py apply does this).
    (output / f"{name}.render.json").write_text(json.dumps({"schema_version": "1.0", "name": name, "title": heading, "note": note or "",
                                                             "language": language, "graph": graph}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    html = (f'<!doctype html><html lang="{esc(language)}"><head><meta charset="utf-8"><title>{esc(heading)}</title>'
            f'<style>body{{margin:0;background:#F2F3F3;font-family:{SANS}}} .wrap{{padding:24px;overflow:auto}} svg{{background:#fff;box-shadow:0 1px 4px rgba(35,47,62,.15);max-width:none}}</style>'
            f'</head><body><div class="wrap">{svg}</div></body></html>\n')
    (output / f"{name}.aws.html").write_text(html, encoding="utf-8")
    (output / "diagram-qa.json").write_text(json.dumps(qa, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return qa


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--name", default="as-is")
    parser.add_argument("--title")
    parser.add_argument("--note", help="one line under the legend, e.g. what the arrows mean")
    parser.add_argument("--icons", type=Path, help="aws-icons folder of the aws-diagram-design skill; default: found beside this skill or in the client's skills folder")
    parser.add_argument("--language", default="en")
    args = parser.parse_args()
    if Path(args.name).name != args.name or args.name in {".", ".."}:
        parser.error("name must be a filename stem")
    try:
        graph = json.loads(args.graph.read_text(encoding="utf-8"))
        roots = icon_roots(args.icons)
        qa = render(graph, args.output, args.name, args.title, args.note, roots[0] if roots else None, args.language)
        print(json.dumps({"status": qa["status"], "svg": qa["files"]["svg"], "icons": qa["checks"]["icons"]["status"], "size": qa["size"]}, ensure_ascii=False))
        return 0 if qa["status"] == "pass" else 1
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(f"AWS diagram stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

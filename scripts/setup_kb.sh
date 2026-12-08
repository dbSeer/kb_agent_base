#!/usr/bin/env bash
# Create the AWS side of one industry accelerator: bucket, KB role, Managed KB,
# S3 data source, metadata sidecars, first sync. Prints the IDs to put in
# .env (KB_ID, KB_DATA_SOURCE_ID, KB_BUCKET).
#
#   AWS_PROFILE=<profile> scripts/setup_kb.sh health-insurance "US medical insurance open enrollment docs"
#
# Needs: docs in <industry>/docs/ with a manifest.csv (insurer/title/source_url/...).
# Gotchas learned on the first one (7 Dec 2026):
#  - connectorParameters must be a JSON OBJECT, not a JSON string.
#  - Managed KBs reject RetrieveAndGenerate and vectorSearchConfiguration:
#    query with Retrieve + managedSearchConfiguration (app/core.py does).
set -euo pipefail
IND=$1; DESC=${2:-"$IND documents"}
REGION=${AWS_REGION:-us-east-1}
ACCT=$(aws sts get-caller-identity --query Account --output text)
B=kb-accel-$IND-$ACCT
ROLE=KbAccel$(echo "$IND" | perl -pe 's/(^|-)(\w)/\U$2/g')Role
ROOT=$(cd "$(dirname "$0")/.." && pwd); TMP=$(mktemp -d)

aws s3api head-bucket --bucket "$B" 2>/dev/null || aws s3api create-bucket --bucket "$B" --region "$REGION" >/dev/null
aws s3api put-public-access-block --bucket "$B" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3 sync "$ROOT/$IND/docs" "s3://$B/docs/" --exclude "*" --include "*.pdf" --include "*.html" \
  --include "*.docx" --include "*.txt" --include "*.md" --only-show-errors
python3 "$ROOT/scripts/make_metadata.py" "$ROOT/$IND/docs" "$TMP/meta"
aws s3 sync "$TMP/meta" "s3://$B/docs/" --only-show-errors

cat > "$TMP/trust.json" <<J
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"bedrock.amazonaws.com"},"Action":"sts:AssumeRole","Condition":{"StringEquals":{"aws:SourceAccount":"$ACCT"}}}]}
J
cat > "$TMP/s3.json" <<J
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["s3:GetObject","s3:ListBucket"],"Resource":["arn:aws:s3:::$B","arn:aws:s3:::$B/*"],"Condition":{"StringEquals":{"aws:ResourceAccount":"$ACCT"}}},{"Effect":"Allow","Action":["cloudwatch:PutMetricData","logs:CreateLogStream","logs:PutLogEvents","logs:DescribeLogStreams"],"Resource":"*"}]}
J
aws iam get-role --role-name "$ROLE" >/dev/null 2>&1 || \
  aws iam create-role --role-name "$ROLE" --assume-role-policy-document "file://$TMP/trust.json" >/dev/null
aws iam put-role-policy --role-name "$ROLE" --policy-name s3-read --policy-document "file://$TMP/s3.json"
sleep 10

KB=$(aws bedrock-agent create-knowledge-base --region "$REGION" --name "kb-accel-$IND" --description "$DESC" \
  --role-arn "arn:aws:iam::$ACCT:role/$ROLE" \
  --knowledge-base-configuration '{"type":"MANAGED","managedKnowledgeBaseConfiguration":{"embeddingModelType":"MANAGED"}}' \
  --tags "project=kb-accelerators,industry=$IND" --query knowledgeBase.knowledgeBaseId --output text)
until [ "$(aws bedrock-agent get-knowledge-base --region "$REGION" --knowledge-base-id "$KB" --query knowledgeBase.status --output text)" = ACTIVE ]; do sleep 5; done

CFG='{"type":"MANAGED_KNOWLEDGE_BASE_CONNECTOR","managedKnowledgeBaseConnectorConfiguration":{"mediaExtractionConfiguration":{"imageExtractionConfiguration":{"imageExtractionStatus":"ENABLED"}},"connectorParameters":{"type":"S3","version":"1","aclEnabled":false,"connectionConfiguration":{"bucketName":"'$B'","bucketOwnerAccountId":"'$ACCT'"},"filterConfiguration":{"maxFileSizeInMegaBytes":"500"}}}}'
DS=$(aws bedrock-agent create-data-source --region "$REGION" --knowledge-base-id "$KB" --name "s3-$IND-docs" \
  --data-deletion-policy DELETE --data-source-configuration "$CFG" --query dataSource.dataSourceId --output text)
until [ "$(aws bedrock-agent get-data-source --region "$REGION" --knowledge-base-id "$KB" --data-source-id "$DS" --query dataSource.status --output text)" = AVAILABLE ]; do sleep 10; done
aws bedrock-agent start-ingestion-job --region "$REGION" --knowledge-base-id "$KB" --data-source-id "$DS" --query ingestionJob.ingestionJobId --output text

echo; echo "bucket: $B"; echo "role:   $ROLE"; echo "KB id:  $KB"; echo "DS id:  $DS"

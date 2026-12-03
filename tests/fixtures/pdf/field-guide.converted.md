## Field Guide to the Archive Bucket

A short tutorial written for the DocProof test suite. All names are made up.

## 1. Create the bucket

Create a bucket to hold the archive:

```
aws s3 mb s3://field-guide-archive
```

The command prints the name of the new bucket:

```
make_bucket: field-guide-archive
```

## 2. Tag it

Tags make the bucket easy to ﬁnd later:

```
aws s3api put-bucket-tagging --bucket field-guide-archive \
    --tagging “TagSet=[{Key=team,Value=docs}]”
```

## 3. Upload the notes

Infrequent access is cheaper for ﬁles that are rarely read:

```
aws s3 cp notes.txt s3://field-guide-archive/notes.txt \
```

```
--storage-class STANDARD_IA
```

## 4. List what is there

```
$ aws s3 ls s3://field-guide-archive –recursive
```

## 5. Check from Python

```python
import boto3
listing = boto3.client("s3").list_objects_v2(Bucket="field-guide-archive")
for item in listing["Contents"]:
print(item["Key"])
```

## 6. Clean up

- Empty the bucket:

  ```
  aws s3 rm s3://field-guide-archive --recursive
  ```

- Remove it:

      aws s3 rb s3://field-guide-archive

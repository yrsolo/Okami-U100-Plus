import base64
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import re
import ssl
import subprocess
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import urlopen

from .config import LOCAL, save

CA_URL = "https://www.amazontrust.com/repository/AmazonRootCA1.pem"
CA_SHA256 = "8ecde6884f3d87b1125ba31ac3fcb13d7016de7f57cc904fe1cb97c6ae98196e"


def client(config):
    import boto3
    from botocore.config import Config
    exported = subprocess.run(["aws", "configure", "export-credentials", "--profile", config["aws_profile"], "--format", "process"],
                              capture_output=True, timeout=30)
    if exported.returncode:
        raise RuntimeError("AWS CLI profile is not authenticated")
    credentials = json.loads(exported.stdout)
    return boto3.client("s3", region_name=config["s3_region"],
                        endpoint_url="https://s3." + config["s3_region"] + ".amazonaws.com",
                        aws_access_key_id=credentials["AccessKeyId"], aws_secret_access_key=credentials["SecretAccessKey"],
                        aws_session_token=credentials.get("SessionToken"),
                        config=Config(signature_version="s3v4", connect_timeout=8, read_timeout=15,
                                      retries={"max_attempts": 1}, s3={"addressing_style": "virtual"}))


def normalize_url(url, content_type):
    if not re.fullmatch(r"application/okami-stage-[0-9a-f]{32}\.sh", content_type):
        raise ValueError("Invalid installer content type")
    parts = urlsplit(url)
    pairs = parts.query.split("&")
    selected = [part for part in pairs if part.startswith("response-content-type=")]
    if len(selected) != 1 or unquote(selected[0].split("=", 1)[1]) != content_type:
        raise ValueError("Signed content type differs from installer")
    query = "&".join([part for part in pairs if part != selected[0]] + ["response-content-type=" + content_type])
    result = urlunsplit(parts._replace(query=query))
    if len(result.encode()) >= 4096 or len((parts.path + "?" + query).encode()) + 512 >= 6144:
        raise ValueError("Signed URL exceeds the firmware request buffer")
    if result.rsplit("/", 1)[1] != content_type.split("/", 1)[1]:
        raise ValueError("Firmware would choose an unsafe filename")
    return result


def verify_download(config, url, body, content_type):
    certificate = LOCAL / "AmazonRootCA1.pem"
    if not certificate.exists():
        with urlopen(CA_URL, timeout=15) as response:
            pem = response.read(8193)
        if len(pem) > 8192:
            raise ValueError("CA certificate exceeds bound")
        certificate.write_bytes(pem)
    der = ssl.PEM_cert_to_DER_cert(certificate.read_text(encoding="ascii"))
    if hashlib.sha256(der).hexdigest() != CA_SHA256:
        raise ValueError("Unexpected Amazon root certificate")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != config["s3_bucket"] + ".s3." + config["s3_region"] + ".amazonaws.com":
        raise ValueError("Unexpected S3 delivery host")
    context = ssl.create_default_context(cafile=str(certificate))
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
    stream = http.client.HTTPSConnection(parts.hostname, timeout=15, context=context)
    try:
        stream.request("GET", parts.path + "?" + parts.query, headers={"User-Agent": "okami-ssh-delivery-check"})
        response = stream.getresponse()
        received = response.read(len(body) + 1)
        if response.status != 200 or received != body or response.getheader("Content-Type") != content_type:
            raise RuntimeError("S3 delivery bytes or content type differ")
    finally:
        stream.close()


def upload(config, state):
    body = (LOCAL / "bootstrap.sh").read_bytes()
    if hashlib.sha256(body).hexdigest() != state["bootstrap_sha256"] or state["post_attempted"]:
        raise ValueError("Bootstrap changed or has already been submitted")
    if (LOCAL / "delivery.json").exists():
        cleanup(config, state)
    service = client(config)
    key = "okami-ssh/" + state["token"] + "/bootstrap.sh"
    result = service.put_object(Bucket=config["s3_bucket"], Key=key, Body=body,
                                ContentType="application/octet-stream", ContentMD5=base64.b64encode(hashlib.md5(body).digest()).decode(),
                                ServerSideEncryption="AES256", Metadata={"okami-install-id": state["token"]})
    delivery = {"bucket": config["s3_bucket"], "key": key, "version_id": result.get("VersionId"),
                "token": state["token"],
                "expires_utc": (datetime.now(timezone.utc) + timedelta(seconds=900)).isoformat()}
    save(LOCAL / "delivery.json", delivery)
    content_type = "application/" + state["filename"]
    url = service.generate_presigned_url("get_object", Params={"Bucket": config["s3_bucket"], "Key": key,
                                                                  "ResponseContentType": content_type}, ExpiresIn=900)
    url = normalize_url(url, content_type)
    # Save the exact cleanup identity even if the following GET fails.
    delivery["url"] = url
    save(LOCAL / "delivery.json", delivery)
    verify_download(config, url, body, content_type)
    delivery["verified"] = True
    save(LOCAL / "delivery.json", delivery)
    return {"uploaded": True, "tls12_bytes_verified": True, "bytes": len(body), "expires_utc": delivery["expires_utc"]}


def cleanup(config, state):
    from botocore.exceptions import ClientError
    path = LOCAL / "delivery.json"
    if not path.exists():
        return {"delivery_removed": True}
    delivery = json.loads(path.read_text(encoding="utf-8"))
    expected = "okami-ssh/" + state["token"] + "/bootstrap.sh"
    if delivery["bucket"] != config["s3_bucket"] or delivery["key"] != expected or delivery["token"] != state["token"]:
        raise ValueError("Cleanup identity differs from this installation")
    service = client(config)
    options = {"Bucket": delivery["bucket"], "Key": delivery["key"]}
    if delivery.get("version_id"):
        options["VersionId"] = delivery["version_id"]
    try:
        head = service.head_object(**options)
    except ClientError as error:
        if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 404:
            raise
    else:
        if head.get("Metadata", {}).get("okami-install-id") != state["token"]:
            raise ValueError("S3 object is not this installation's package")
        service.delete_object(**options)
    path.unlink()
    return {"delivery_removed": True}

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

from .common import docker_function
from .policy_config import PolicyConfig
from .storage import Storage


def _queue(scope: Construct, construct_id: str, visibility: Duration) -> tuple[sqs.Queue, sqs.Queue]:
    dlq = sqs.Queue(scope, f"{construct_id}Dlq", retention_period=Duration.days(14),
                    encryption=sqs.QueueEncryption.SQS_MANAGED, enforce_ssl=True)
    queue = sqs.Queue(scope, construct_id, visibility_timeout=visibility, encryption=sqs.QueueEncryption.SQS_MANAGED,
                      enforce_ssl=True, dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=5, queue=dlq))
    return queue, dlq


class Pipeline(Construct):
    def __init__(self, scope: Construct, construct_id: str, *, src: str, storage: Storage,
                 policy: PolicyConfig) -> None:
        super().__init__(scope, construct_id)
        env = {
            "TABLE_NAME": storage.table.table_name,
            "QUARANTINE_BUCKET": storage.quarantine.bucket_name,
            "DOCUMENTS_BUCKET": storage.documents.bucket_name,
            "FORENSICS_BUCKET": storage.forensics.bucket_name,
            "ALERT_TOPIC_ARN": storage.alerts.topic_arn,
            "POWERTOOLS_SERVICE_NAME": "docsvc-pipeline",
            **policy.env_vars,
        }

        def fn(construct_id_: str, handler: str, **kwargs) -> lambda_.DockerImageFunction:
            return docker_function(self, construct_id_, src=src, handler=handler, environment=env, **kwargs)

        mark = fn("MarkUploaded", "pipeline.steps.mark_uploaded")
        validate = fn("Validate", "pipeline.validator.handler", timeout=Duration.minutes(10),
                      memory_mib=1769, ephemeral_mib=4096)
        promote = fn("Promote", "pipeline.steps.promote", timeout=Duration.minutes(15), memory_mib=1024)
        finalize = fn("Finalize", "pipeline.steps.finalize", timeout=Duration.minutes(15), memory_mib=1024)
        dispatcher = fn("Dispatcher", "pipeline.dispatcher.handler")
        self.promote_role = promote.role

        for f in (mark, validate, promote, finalize):
            storage.table.grant_read_write_data(f)
        storage.quarantine.grant_delete(mark)
        storage.quarantine.grant_read(validate)
        policy.grant_read(validate)
        for f in (promote, finalize):
            storage.quarantine.grant_read(f)
            storage.quarantine.grant_delete(f)
        storage.documents.grant_read_write(promote)
        storage.forensics.grant_read_write(finalize)
        storage.alerts.grant_publish(finalize)

        self.scan_queue, scan_dlq = _queue(self, "ScanQueue", Duration.minutes(5))
        ingest_queue, ingest_dlq = _queue(self, "IngestQueue", Duration.minutes(3))
        events.Rule(
            self, "QuarantineObjectCreated",
            event_pattern=events.EventPattern(
                source=["aws.s3"], detail_type=["Object Created"],
                detail={"bucket": {"name": [storage.quarantine.bucket_name]},
                        "object": {"key": [{"prefix": "incoming/"}]}}),
            targets=[targets.SqsQueue(ingest_queue)],
        )
        dispatcher.add_event_source(lambda_events.SqsEventSource(
            ingest_queue, batch_size=10, max_batching_window=Duration.seconds(1), report_batch_item_failures=True))

        self.state_machine = self._state_machine(mark, validate, promote, finalize)
        self.state_machine.grant_start_execution(dispatcher)
        dispatcher.add_environment("STATE_MACHINE_ARN", self.state_machine.state_machine_arn)

        action = cw_actions.SnsAction(storage.alerts)
        for alarm_id, metric, threshold in (
            ("WorkflowFailed", self.state_machine.metric_failed(period=Duration.minutes(5)), 1),
            ("IngestDlqNotEmpty", ingest_dlq.metric_approximate_number_of_messages_visible(), 1),
            ("ScanDlqNotEmpty", scan_dlq.metric_approximate_number_of_messages_visible(), 1),
            ("ScanBacklogTooOld", self.scan_queue.metric_approximate_age_of_oldest_message(), 300),
        ):
            cw.Alarm(self, alarm_id, metric=metric, threshold=threshold, evaluation_periods=1,
                     treat_missing_data=cw.TreatMissingData.NOT_BREACHING).add_alarm_action(action)

    def _state_machine(self, mark, validate, promote, finalize) -> sfn.StateMachine:
        ids = {"documentId": sfn.JsonPath.string_at("$.documentId"), "bucket": sfn.JsonPath.string_at("$.bucket"),
               "key": sfn.JsonPath.string_at("$.key"), "versionId": sfn.JsonPath.string_at("$.versionId")}

        def invoke(construct_id: str, function, result_path: str, payload=None,
                   timeout=Duration.minutes(5)) -> tasks.LambdaInvoke:
            task = tasks.LambdaInvoke(
                self, construct_id, lambda_function=function, payload_response_only=True, result_path=result_path,
                payload=payload or sfn.TaskInput.from_json_path_at("$"), task_timeout=sfn.Timeout.duration(timeout))
            task.add_retry(errors=["States.TaskFailed"], interval=Duration.seconds(2), max_attempts=3,
                           backoff_rate=2.0, jitter_strategy=sfn.JitterType.FULL)
            return task

        def outcome(construct_id: str, result: str, error, scan=None) -> sfn.Pass:
            parameters = {**ids, "outcome": result, "error": error}
            if scan is not None:
                parameters["scan"] = scan
            return sfn.Pass(self, construct_id, parameters=parameters, result_path="$.finalize")

        finalize_task = invoke("Finalize", finalize, "$.finalizeResult",
                               payload=sfn.TaskInput.from_json_path_at("$.finalize"), timeout=Duration.minutes(15))
        finalize_task.add_catch(sfn.Fail(self, "FinalizeFailed", error="FinalizeFailed",
                                         cause="Terminal document state could not be recorded"),
                                result_path="$.failure")
        finalize_task.next(sfn.Succeed(self, "Finalized"))

        failed = outcome("PrepareFailed", "FAILED",
                         {"code": "PROCESSING_FAILED", "message": sfn.JsonPath.string_at("$.failure.Error")})
        upload_rejected = outcome("PrepareUploadRejected", "REJECTED", sfn.JsonPath.object_at("$.upload.error"))
        type_rejected = outcome("PrepareTypeRejected", "REJECTED", sfn.JsonPath.object_at("$.validation.error"))
        infected = outcome("PrepareInfected", "INFECTED",
                           {"code": "MALWARE_DETECTED", "message": "Malware detected; the document was quarantined"},
                           scan=sfn.JsonPath.object_at("$.scan"))
        scan_error = outcome("PrepareScanError", "SCAN_FAILED",
                             {"code": "SCAN_FAILED", "message": sfn.JsonPath.string_at("$.scan.detail")},
                             scan=sfn.JsonPath.object_at("$.scan"))
        scan_failed = outcome("PrepareScanFailed", "SCAN_FAILED",
                              {"code": "SCAN_FAILED", "message": sfn.JsonPath.string_at("$.failure.Error")})
        for state in (failed, upload_rejected, type_rejected, infected, scan_error, scan_failed):
            state.next(finalize_task)

        mark_task = invoke("MarkUploaded", mark, "$.upload")
        validate_task = invoke("ValidateType", validate, "$.validation", timeout=Duration.minutes(10))
        promote_task = invoke("Promote", promote, "$.promote", timeout=Duration.minutes(15),
                              payload=sfn.TaskInput.from_object({**ids, "scan": sfn.JsonPath.object_at("$.scan")}))
        for task in (mark_task, validate_task, promote_task):
            task.add_catch(failed, errors=["States.ALL"], result_path="$.failure")

        scan_task = tasks.SqsSendMessage(
            self, "MalwareScan", queue=self.scan_queue,
            integration_pattern=sfn.IntegrationPattern.WAIT_FOR_TASK_TOKEN,
            message_body=sfn.TaskInput.from_object({"taskToken": sfn.JsonPath.task_token, **ids}),
            heartbeat_timeout=sfn.Timeout.duration(Duration.minutes(5)),
            task_timeout=sfn.Timeout.duration(Duration.hours(2)),
            result_path="$.scan",
        )
        scan_task.add_retry(errors=["States.HeartbeatTimeout", "States.Timeout"], interval=Duration.seconds(30),
                            max_attempts=2, backoff_rate=2.0)
        scan_task.add_catch(scan_failed, errors=["States.ALL"], result_path="$.failure")

        definition = mark_task.next(
            sfn.Choice(self, "UploadAccepted?")
            .when(sfn.Condition.string_equals("$.upload.outcome", "PROCEED"),
                  validate_task.next(
                      sfn.Choice(self, "TypeValid?")
                      .when(sfn.Condition.string_equals("$.validation.verdict", "PASS"),
                            scan_task.next(
                                sfn.Choice(self, "ScanVerdict?")
                                .when(sfn.Condition.string_equals("$.scan.verdict", "CLEAN"),
                                      promote_task.next(sfn.Succeed(self, "Stored")))
                                .when(sfn.Condition.string_equals("$.scan.verdict", "INFECTED"), infected)
                                .otherwise(scan_error)))
                      .otherwise(type_rejected)))
            .when(sfn.Condition.string_equals("$.upload.outcome", "REJECT"), upload_rejected)
            .otherwise(sfn.Succeed(self, "Ignored"))
        )
        return sfn.StateMachine(
            self, "DocumentIngestion", definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD, timeout=Duration.hours(4), tracing_enabled=True,
            logs=sfn.LogOptions(destination=logs.LogGroup(self, "WorkflowLogs",
                                                          retention=logs.RetentionDays.ONE_MONTH),
                                level=sfn.LogLevel.ERROR),
        )


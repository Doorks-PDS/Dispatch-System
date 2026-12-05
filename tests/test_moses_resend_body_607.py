"""Resend body regression: real transport/workflow with offline provider doubles.

Every test intercepts the network boundary before execution. No real recipient,
credential, provider request, company data or existing ledger is used.
"""
import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from app.services import moses_email_transport as transport
from app.services import moses_pds_document_email as delivery


class OfflineReply:
    status = 200

    def __init__(self, payload=None):
        self.payload = payload if payload is not None else {'id': 'offline-message-607'}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return json.dumps(self.payload).encode('utf-8')


class ResendBody607Tests(unittest.TestCase):
    def setUp(self):
        self.environ = patch.dict(os.environ, {
            'MOSES_EMAIL_PROVIDER': 'resend',
            'RESEND_API_KEY': 're_offline_test_never_sent',
            'MOSES_DOCUMENTS_FROM': 'sender@example.com',
            'MOSES_PDS_DOCUMENT_SEND_ENABLED': 'true',
            'MOSES_PDS_ESTIMATES_REPLY_TO': 'estimates@example.com',
            'MOSES_PDS_INVOICES_REPLY_TO': 'invoices@example.com',
            'MOSES_PDS_GENERAL_EMAIL': 'office@example.com',
            'MOSES_PDS_ESTIMATES_CC': '',
            'MOSES_PDS_INVOICES_CC': '',
        })
        self.environ.start()
        self.addCleanup(self.environ.stop)
        self.calls = []
        self.network = patch.object(transport, 'urlopen', side_effect=self.accept)
        self.network.start()
        self.addCleanup(self.network.stop)
        self.message = {
            'from': 'sender@example.com', 'to': 'recipient@example.com',
            'cc': [], 'reply_to': 'reply@example.com', 'subject': 'Invoice JS99999',
            'text': 'Please review the attached invoice JS99999 for Offline Test Customer.'
                    '\n\nReply to this message with questions.',
        }
        self.pdf = b'%PDF-1.7 synthetic offline attachment'
        self.key = hashlib.sha256(b'offline-approved-document-607').hexdigest()

    def accept(self, request, timeout):
        self.calls.append(request)
        return OfflineReply()

    def send(self, message=None, **overrides):
        params = {'message': self.message if message is None else message,
                  'attachment': self.pdf, 'filename': 'JS99999.pdf',
                  'mime': 'application/pdf', 'idempotency_key': self.key}
        params.update(overrides)
        return transport.send_resend_attachment(**params)

    def assert_rejected_before_network(self, function, status=422):
        before = len(self.calls)
        with self.assertRaises(HTTPException) as raised:
            function()
        self.assertEqual(raised.exception.status_code, status)
        self.assertEqual(len(self.calls), before)

    def test_automatic_copies_fit_alongside_a_full_original_recipient_list(self):
        recipients=['one@example.test', 'two@example.test']
        copies=[f'cc{i}@example.test' for i in range(10)]
        internal=('invoice@prioritydoors.com','office@prioritydoors.com')
        self.send({**self.message, 'to':recipients, 'cc':copies}, extra_cc=internal)
        self.assertEqual(json.loads(self.calls[-1].data)['cc'],[*copies,*internal])

    def test_multiline_body_reaches_provider_unchanged_with_attachment_and_idempotency(self):
        for text in (self.message['text'], 'First paragraph.\r\n\r\nSecond paragraph.',
                     'Line one\n\tIndented detail — café', 'Single line stays valid.'):
            with self.subTest(text=text):
                self.assertEqual(self.send({**self.message, 'text': text}), 'offline-message-607')
                request = self.calls[-1]
                payload = json.loads(request.data)
                self.assertEqual(payload['text'], text)
                self.assertEqual(payload['subject'], self.message['subject'])
                self.assertEqual(payload['reply_to'], self.message['reply_to'])
                self.assertEqual(payload['to'], [self.message['to']])
                self.assertEqual(base64.b64decode(payload['attachments'][0]['content']), self.pdf)
                self.assertEqual(payload['attachments'][0]['filename'], 'JS99999.pdf')
                self.assertEqual(request.get_header('Idempotency-key'), self.key)
                self.assertEqual(request.full_url, 'https://api.resend.com/emails')
                self.assertNotIn('re_offline_test_never_sent', json.dumps(payload))

    def test_header_injection_is_still_rejected_before_network(self):
        for field in ('from', 'to', 'cc', 'reply_to', 'subject'):
            for ending in ('\r', '\n', '\r\n'):
                with self.subTest(field=field, ending=repr(ending)):
                    value = 'valid@example.com' + ending + 'Bcc: other@example.com'
                    # Sender readiness is independently checked and may reject
                    # malformed identities with 503 before header validation.
                    expected = (503 if field == 'from' and
                                transport.provider() == 'resend' else 422)
                    try:
                        self.send({**self.message, field: value})
                    except HTTPException as error:
                        self.assertIn(error.status_code, (422, expected))
                    else:
                        self.fail('Email header injection was accepted')
                    self.assertEqual(self.calls, [])

    def test_empty_null_and_invalid_body_types_are_rejected_before_network(self):
        for value in (None, '', ' \t\r\n ', 7, [], {}, b'body', 'Hello\x00world'):
            with self.subTest(value=repr(value)):
                self.assert_rejected_before_network(lambda: self.send({**self.message, 'text': value}))
        missing = dict(self.message)
        del missing['text']
        self.assert_rejected_before_network(lambda: self.send(missing))

    def test_attachment_limits_and_idempotency_validation_are_preserved(self):
        cases = (
            {'attachment': b''}, {'attachment': b'not a PDF'},
            {'attachment': b'%PDF' + b'x' * (10 * 1024 * 1024)},
            {'filename': '../invoice.pdf'}, {'filename': 'invoice.pdf\nBcc:evil'},
            {'filename': 'x' * 181 + '.pdf'}, {'mime': 'image/png'},
            {'idempotency_key': ''}, {'idempotency_key': 'not-an-approved-fingerprint'},
        )
        for overrides in cases:
            with self.subTest(fields=tuple(overrides)):
                self.assert_rejected_before_network(lambda: self.send(**overrides))

    def test_sender_provider_and_key_readiness_still_block_send(self):
        for variable, value in (('MOSES_EMAIL_PROVIDER', 'smtp'),
                                ('RESEND_API_KEY', ''),
                                ('MOSES_DOCUMENTS_FROM', 'other@example.com')):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: value}):
                self.assert_rejected_before_network(lambda: self.send(), status=503)

    def test_recipient_deduplication_and_limits_are_unchanged(self):
        self.send({**self.message, 'to': ['first@example.com', 'second@example.com'],
                   'cc': ['first@example.com', 'copy@example.com', 'COPY@example.com']})
        payload = json.loads(self.calls[-1].data)
        self.assertEqual(payload['to'], ['first@example.com', 'second@example.com'])
        self.assertEqual(payload['cc'], ['copy@example.com'])
        for field in ('to', 'cc'):
            self.assert_rejected_before_network(lambda: self.send({
                **self.message, field: [f'user{i}@example.com' for i in range(11)]}))
        self.assert_rejected_before_network(lambda: self.send({
            **self.message, 'to': [f'to{i}@example.com' for i in range(7)],
            'cc': [f'cc{i}@example.com' for i in range(6)]}))

    def test_provider_response_without_acceptance_id_is_not_success(self):
        with patch.object(transport, 'urlopen', return_value=OfflineReply({})):
            with self.assertRaises(RuntimeError):
                self.send()

    def test_local_validation_has_explicit_not_sent_type_before_request(self):
        for message in ({**self.message, 'text': None},
                        {**self.message, 'subject': 'Subject\nBcc:other@example.com'},
                        {**self.message, 'to': []}, {}, []):
            with self.subTest(message_type=type(message).__name__):
                with self.assertRaises(transport.EmailNotSentError):
                    self.send(message)
                self.assertEqual(self.calls, [])
        for variable, value in (('MOSES_EMAIL_PROVIDER', 'smtp'),
                                ('RESEND_API_KEY', ''),
                                ('MOSES_DOCUMENTS_FROM', 'other@example.com')):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: value}):
                with self.assertRaises(transport.EmailNotSentError) as failure:
                    self.send()
                self.assertEqual(failure.exception.status_code, 503)
                self.assertEqual(self.calls, [])

    def test_provider_failures_are_never_classified_as_local_not_sent(self):
        from io import BytesIO
        from urllib.error import HTTPError, URLError
        failures = (TimeoutError('offline timeout'), URLError('offline network failure'),
                    HTTPError('https://api.resend.com/emails', 403, 'Forbidden', {},
                              BytesIO(b'{"message":"offline rejection"}')))
        for failure in failures:
            with self.subTest(error_type=type(failure).__name__), patch.object(
                    transport, 'urlopen', side_effect=failure) as provider:
                with self.assertRaises(RuntimeError) as result:
                    self.send()
                self.assertNotIsInstance(result.exception, transport.EmailNotSentError)
                self.assertEqual(provider.call_count, 1)

    def request_for_document(self, root, kind):
        number = 'RE99999' if kind == 'estimate' else 'JS99999'
        folder = root / 'documents'
        folder.mkdir()
        (folder / (number + '.pdf')).write_bytes(self.pdf)
        job = {'id': 'offline-job-607', 'job_number': '1126-999',
               'customer': 'Offline Test Customer', 'contact_email': 'recipient@example.com',
               'status': 'To Be Quoted' if kind == 'estimate' else 'To Be Invoiced'}
        document = {'number': number, 'type': kind, 'filename': number + '.pdf',
                    'job_id': job['id'], 'job_number': job['job_number'],
                    'customer': job['customer']}

        def update_job(job_id, changes):
            self.assertEqual(job_id, job['id'])
            job.update(changes)
            return dict(job)

        request = SimpleNamespace(
            session={'active_platform': 'pds'},
            state=SimpleNamespace(auth_user={'id': 'offline-office-607'}, auth_role='office_admin'),
            app=SimpleNamespace(state=SimpleNamespace(
                data_dir=root,
                documents_store=SimpleNamespace(dir=folder, list_documents=lambda: [dict(document)]),
                calendar_store=SimpleNamespace(list_jobs=lambda: [dict(job)],
                    get_job=lambda job_id: dict(job) if job_id == job['id'] else None,
                    update_job=update_job))),
        )
        return request, number, job

    def test_real_pds_estimate_and_invoice_template_sends_once_after_approval(self):
        for kind in ('estimate', 'invoice'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                request, number, job = self.request_for_document(Path(folder), kind)
                before = len(self.calls)
                preview = delivery.preview(request, kind, number)
                proposal = delivery.propose(request, kind, number)['proposal']
                self.assertFalse(preview['sent'])
                self.assertEqual(len(self.calls), before)
                result = delivery.decide(request, proposal['id'], True)
                self.assertTrue(result['sent'])
                self.assertEqual(result['delivery_status'], 'accepted_by_provider')
                self.assertEqual(len(self.calls), before + 1)
                self.assertEqual(json.loads(self.calls[-1].data)['text'], preview['text'])
                self.assertEqual(proposal['text'], preview['text'])
                ledger = delivery._load(delivery._file(request))
                self.assertEqual(ledger[0]['state'], 'sent')
                self.assertEqual(ledger[0]['provider_message_id'], 'offline-message-607')
                self.assertEqual(job['status'], 'Quote Sent' if kind == 'estimate' else 'Done')
                self.assert_rejected_before_network(
                    lambda: delivery.decide(request, proposal['id'], True), status=409)
                self.assert_rejected_before_network(
                    lambda: delivery.propose(request, kind, number), status=409)

    def test_timeout_keeps_uncertain_hold_and_never_automatically_resends(self):
        with tempfile.TemporaryDirectory() as folder:
            request, number, job = self.request_for_document(Path(folder), 'invoice')
            proposal = delivery.propose(request, 'invoice', number)['proposal']
            with patch.object(transport, 'urlopen', side_effect=TimeoutError('offline timeout')) as provider:
                result = delivery.decide(request, proposal['id'], True)
                self.assertEqual(provider.call_count, 1)
            self.assertFalse(result['sent'])
            self.assertEqual(result['state'], 'uncertain')
            self.assertEqual(delivery._load(delivery._file(request))[0]['state'], 'uncertain')
            self.assertEqual(job['status'], 'To Be Invoiced')
            self.assert_rejected_before_network(
                lambda: delivery.propose(request, 'invoice', number), status=409)
            self.assert_rejected_before_network(
                lambda: delivery.decide(request, proposal['id'], True), status=409)

    def test_disabled_gate_and_technician_approval_cannot_send(self):
        with tempfile.TemporaryDirectory() as folder:
            request, number, job = self.request_for_document(Path(folder), 'invoice')
            proposal = delivery.propose(request, 'invoice', number)['proposal']
            with patch.dict(os.environ, {'MOSES_PDS_DOCUMENT_SEND_ENABLED': 'false'}):
                self.assert_rejected_before_network(
                    lambda: delivery.decide(request, proposal['id'], True), status=503)
            self.assertEqual(delivery._load(delivery._file(request))[0]['state'], 'pending')
            request.state.auth_role = 'tech'
            self.assert_rejected_before_network(
                lambda: delivery.decide(request, proposal['id'], True), status=403)
            self.assertEqual(job['status'], 'To Be Invoiced')


if __name__ == '__main__':
    unittest.main()

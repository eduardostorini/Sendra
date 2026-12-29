import csv
import io
import json

from flask import Response, stream_with_context

from .contacts.validators import safe_csv_value


def stream_csv(fields, load_rows):
    @stream_with_context
    def generate():
        total, rows = load_rows()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(fields)
        yield json.dumps(dict(total=total, csv=output.getvalue())) + "\n"
        output.seek(0)
        output.truncate()
        count = 0
        for count, row in enumerate(rows, 1):
            writer.writerow([safe_csv_value(value) for value in row])
            if count % 500 == 0:
                yield json.dumps(dict(count=count, csv=output.getvalue()), ensure_ascii=False) + "\n"
                output.seek(0)
                output.truncate()
        yield json.dumps(dict(count=count, csv=output.getvalue(), done=True), ensure_ascii=False) + "\n"

    return Response(generate(), mimetype="application/x-ndjson", headers={"X-Accel-Buffering": "no"})

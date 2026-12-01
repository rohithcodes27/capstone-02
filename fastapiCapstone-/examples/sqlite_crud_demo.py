from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.database import Base
from app.db.models import DeviceRow


def main() -> None:
	with TemporaryDirectory() as directory:
		database_path = Path(directory) / "crud_demo.db"
		engine = create_engine(f"sqlite:///{database_path}")
		try:
			Base.metadata.create_all(bind=engine)
			with Session(engine) as session:
				device = DeviceRow(
					device_id="demo-01",
					name="Temporary demo router",
					device_type="router",
					ip_address="192.168.1.250",
					status="online",
				)
				session.add(device)
				session.commit()
				print("Create: session.add() inserts the sample row; commit saves it.")

				device = session.scalar(
					select(DeviceRow).where(DeviceRow.device_id == "demo-01")
				)
				assert device is not None
				print(f"Read: select() retrieves {device.device_id} ({device.status}).")

				device.status = "offline"
				session.commit()
				print("Update: changing the ORM attribute and committing saves the new status.")

				session.delete(device)
				session.commit()
				remaining = session.scalar(
					select(DeviceRow).where(DeviceRow.device_id == "demo-01")
				)
				assert remaining is None
				print("Delete: session.delete() removes the sample row from this temporary database.")
		finally:
			engine.dispose()


if __name__ == "__main__":
	main()
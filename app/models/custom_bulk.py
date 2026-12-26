import json
from app.extensions import db
from app.models.user import utcnow

ENQUIRY_STATUSES = [
    "Pending",
    "New",
    "Under Review",
    "Quotation Sent",
    "Approved",
    "Rejected",
    "In Production",
    "Completed",
]


class UploadedDesign(db.Model):
    __tablename__ = "uploaded_designs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    entity_type = db.Column(db.String(40), nullable=False, index=True)  # custom_order, custom_front, custom_back, custom_ref, bulk_enquiry
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(255), nullable=False, unique=True)
    file_path = db.Column(db.String(500), nullable=False)
    file_url = db.Column(db.String(500), nullable=False)
    file_type = db.Column(db.String(40), nullable=False)
    file_size_bytes = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "entity_type": self.entity_type,
            "original_filename": self.original_filename,
            "file_url": self.file_url,
            "file_type": self.file_type,
            "file_size_bytes": self.file_size_bytes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class CustomOrder(db.Model):
    __tablename__ = "custom_orders"

    id = db.Column(db.Integer, primary_key=True)
    reference_number = db.Column(db.String(40), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    design_id = db.Column(db.Integer, db.ForeignKey("uploaded_designs.id", ondelete="SET NULL"), nullable=True)
    front_design_id = db.Column(db.Integer, db.ForeignKey("uploaded_designs.id", ondelete="SET NULL"), nullable=True)
    back_design_id = db.Column(db.Integer, db.ForeignKey("uploaded_designs.id", ondelete="SET NULL"), nullable=True)

    mode = db.Column(db.String(30), nullable=False, default="design_studio")  # design_studio, upload_design
    customer_name = db.Column(db.String(120), nullable=False)
    customer_email = db.Column(db.String(160), nullable=False, index=True)
    customer_phone = db.Column(db.String(24), nullable=False)

    tshirt_type = db.Column(db.String(40), nullable=False)  # Oversized, Regular
    tshirt_color = db.Column(db.String(60), nullable=False)
    size = db.Column(db.String(16), nullable=False)  # S, M, L, XL, XXL
    quantity = db.Column(db.Integer, nullable=False, default=2)
    print_placement = db.Column(db.String(40), nullable=False)  # Front, Back, Front + Back
    custom_instructions = db.Column(db.Text, nullable=True)

    front_preview_url = db.Column(db.String(500), nullable=True)
    back_preview_url = db.Column(db.String(500), nullable=True)
    reference_images_json = db.Column(db.Text, nullable=True)
    design_config_json = db.Column(db.Text, nullable=True)

    status = db.Column(db.String(40), nullable=False, default="Pending", index=True)
    estimated_quotation = db.Column(db.Numeric(12, 2), nullable=True)
    quotation_notes = db.Column(db.Text, nullable=True)
    internal_notes = db.Column(db.Text, nullable=True)
    is_admin_notified = db.Column(db.Boolean, default=True, nullable=False)

    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    design = db.relationship("UploadedDesign", foreign_keys=[design_id])
    front_design = db.relationship("UploadedDesign", foreign_keys=[front_design_id])
    back_design = db.relationship("UploadedDesign", foreign_keys=[back_design_id])

    def _safe_json(self, raw, fallback):
        if not raw:
            return fallback
        try:
            return json.loads(raw)
        except Exception:
            return fallback

    def to_dict(self, public_safe: bool = False):
        refs = self._safe_json(self.reference_images_json, [])
        cfg = self._safe_json(self.design_config_json, {})
        data = {
            "id": self.id,
            "reference_number": self.reference_number,
            "mode": self.mode,
            "tshirt_type": self.tshirt_type,
            "tshirt_color": self.tshirt_color,
            "size": self.size,
            "quantity": self.quantity,
            "print_placement": self.print_placement,
            "custom_instructions": self.custom_instructions,
            "front_preview_url": self.front_preview_url,
            "back_preview_url": self.back_preview_url,
            "status": self.status,
            "estimated_quotation": float(self.estimated_quotation) if self.estimated_quotation is not None else None,
            "quotation_notes": self.quotation_notes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if not public_safe:
            data.update(
                {
                    "user_id": self.user_id,
                    "design_id": self.design_id,
                    "front_design_id": self.front_design_id,
                    "back_design_id": self.back_design_id,
                    "design": self.design.to_dict() if self.design else None,
                    "front_design": self.front_design.to_dict() if self.front_design else None,
                    "back_design": self.back_design.to_dict() if self.back_design else None,
                    "reference_images": refs,
                    "design_config": cfg,
                    "customer_name": self.customer_name,
                    "customer_email": self.customer_email,
                    "customer_phone": self.customer_phone,
                    "internal_notes": self.internal_notes,
                    "is_admin_notified": self.is_admin_notified,
                }
            )
        return data


class BulkOrderEnquiry(db.Model):
    __tablename__ = "bulk_order_enquiries"

    id = db.Column(db.Integer, primary_key=True)
    reference_number = db.Column(db.String(40), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    design_id = db.Column(db.Integer, db.ForeignKey("uploaded_designs.id", ondelete="SET NULL"), nullable=True)

    contact_name = db.Column(db.String(120), nullable=False)
    organization_name = db.Column(db.String(180), nullable=False, index=True)
    email = db.Column(db.String(160), nullable=False, index=True)
    phone = db.Column(db.String(24), nullable=False)

    tshirt_type = db.Column(db.String(60), nullable=False)
    total_quantity = db.Column(db.Integer, nullable=False)
    size_breakdown_json = db.Column(db.Text, nullable=True)
    tshirt_colors = db.Column(db.String(255), nullable=False)
    printing_requirements = db.Column(db.String(255), nullable=False)
    delivery_location = db.Column(db.String(255), nullable=False)
    expected_delivery_date = db.Column(db.Date, nullable=True)
    additional_instructions = db.Column(db.Text, nullable=True)

    status = db.Column(db.String(40), nullable=False, default="New", index=True)
    estimated_quotation = db.Column(db.Numeric(12, 2), nullable=True)
    quotation_notes = db.Column(db.Text, nullable=True)
    internal_notes = db.Column(db.Text, nullable=True)
    is_admin_notified = db.Column(db.Boolean, default=True, nullable=False)

    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    design = db.relationship("UploadedDesign")

    def to_dict(self, public_safe: bool = False):
        try:
            sizes = json.loads(self.size_breakdown_json) if self.size_breakdown_json else {}
        except Exception:
            sizes = {}
        data = {
            "id": self.id,
            "reference_number": self.reference_number,
            "organization_name": self.organization_name,
            "tshirt_type": self.tshirt_type,
            "total_quantity": self.total_quantity,
            "size_breakdown": sizes,
            "tshirt_colors": self.tshirt_colors,
            "printing_requirements": self.printing_requirements,
            "delivery_location": self.delivery_location,
            "expected_delivery_date": self.expected_delivery_date.isoformat() if self.expected_delivery_date else None,
            "status": self.status,
            "estimated_quotation": float(self.estimated_quotation) if self.estimated_quotation is not None else None,
            "quotation_notes": self.quotation_notes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if not public_safe:
            data.update(
                {
                    "user_id": self.user_id,
                    "design_id": self.design_id,
                    "design": self.design.to_dict() if self.design else None,
                    "contact_name": self.contact_name,
                    "email": self.email,
                    "phone": self.phone,
                    "additional_instructions": self.additional_instructions,
                    "internal_notes": self.internal_notes,
                    "is_admin_notified": self.is_admin_notified,
                }
            )
        return data

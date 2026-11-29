import { Link } from "react-router-dom";
import { Compass } from "lucide-react";

import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";

export function NotFoundPage() {
  return (
    <div className="mx-auto max-w-lg py-16">
      <EmptyState
        icon={Compass}
        badge="404"
        title="Page not found"
        description="The route you requested does not exist in OpsPilot. Use the navigation rail or return to the Overview Dashboard."
        action={
          <Button asChild size="sm">
            <Link to="/">Return to Overview</Link>
          </Button>
        }
      />
    </div>
  );
}

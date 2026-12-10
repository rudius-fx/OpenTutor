"use client"

import { useEffect } from "react"
import {
  CircleCheckIcon,
  InfoIcon,
  Loader2Icon,
  OctagonXIcon,
  TriangleAlertIcon,
} from "lucide-react"
import { useTheme } from "next-themes"
import { Toaster as Sonner, toast, type ToasterProps } from "sonner"
import { setApiErrorNotifier, type ApiError } from "@/lib/api/client"
import { subscribeUiEvents } from "@/lib/ui-events"
import { showAdaptationToast } from "@/components/shared/adaptation-toast"

function showApiErrorToast(err: ApiError): void {
  const description =
    err.status === 429
      ? "Rate limit reached. Please wait a moment."
      : err.status === 503
        ? "Service temporarily unavailable."
        : err.detail || err.message
  toast.error("Request failed", { description, duration: 5000 })
}

const Toaster = ({ ...props }: ToasterProps) => {
  const { theme = "system" } = useTheme()

  useEffect(() => {
    const unregisterApiNotifier = setApiErrorNotifier(showApiErrorToast)
    const unsubscribeEvents = subscribeUiEvents((event) => {
      if (event.type === "warning") {
        toast.warning(event.message)
      } else if (event.type === "adaptation") {
        showAdaptationToast(
          event.explanation,
          event.operations,
          event.onUndo,
          event.interventionIds,
        )
      }
    })
    return () => {
      unregisterApiNotifier()
      unsubscribeEvents()
    }
  }, [])

  return (
    <Sonner
      theme={theme as ToasterProps["theme"]}
      className="toaster group"
      icons={{
        success: <CircleCheckIcon className="size-4" />,
        info: <InfoIcon className="size-4" />,
        warning: <TriangleAlertIcon className="size-4" />,
        error: <OctagonXIcon className="size-4" />,
        loading: <Loader2Icon className="size-4 animate-spin" />,
      }}
      style={
        {
          "--normal-bg": "var(--popover)",
          "--normal-text": "var(--popover-foreground)",
          "--normal-border": "var(--border)",
          "--border-radius": "var(--radius)",
        } as React.CSSProperties
      }
      {...props}
    />
  )
}

export { Toaster }
